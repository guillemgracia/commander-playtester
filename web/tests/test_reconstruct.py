import json
import threading
import time

import pytest

from app import corrections, judge, llm, rebuild, reconstruct as rc, videos as v
from tests.test_videos import DECKS, GAME_TALK, all_decks, claude, fix, game, info, main, offline, one, only, step, upload, vids, web  # noqa: F401

FILLER = "and they talk about the weather for a while, nothing happens at all here. " * 5
SAID = {"land": "plays the land", "cast": "now casts the card"}


def words(n, p): return f"number {n} {p['seat']} {SAID[p['action']]} {p['cards'][0].replace(',', '')} right now"


def transcript(g): return "\n".join(f"[{n}:00] {words(n, p)}. {FILLER}" for n, p in enumerate(g["plays"], 1))


def reader(g, asked, forget=(), **more):
    """A model that writes down every play whose words are in the part, but not those in `forget`."""
    def ask(task, prompt, schema, system="", prefer=None):
        asked.append((task, prompt))
        if "<findings>" in prompt: return llm.Answer(more.get("fix") or fix(), "big model")
        if "<part>" not in prompt: return llm.Answer(json.loads(json.dumps(more["first"])), "small model")
        part = prompt.split("<part>")[1].split("</part>")[0]
        plays = [{**json.loads(json.dumps(p)), "evidence": words(n, p)} for n, p in enumerate(g["plays"], 1) if words(n, p) in part and n not in forget]
        last = "number 36 " in part
        return llm.Answer({"game": "over" if last else "playing", "players": g["players"] if not asked[1:] else [], "plays": plays, "winner": "Prof" if last else "",
                           "winner_evidence": words(36, g["plays"][35]), "eliminated": []}, "big model")
    return ask


@pytest.fixture
def on(vids, monkeypatch):  # noqa: F811
    monkeypatch.setitem(v.DEFAULTS, "rebuilds", 3)
    monkeypatch.setattr(vids, "rebuilder", None)
    return vids


def saved(vids, folder="matches"): return json.loads((getattr(vids, folder) / "abcdefghijk.json").read_text())


def test_a_nearly_empty_reading_is_done_again_in_parts(web, on, monkeypatch):  # noqa: F811
    g, asked = game(), []
    monkeypatch.setattr(rc, "SIZE", 4000)
    monkeypatch.setattr(main.llm, "ask", reader(g, asked, first={**g, "plays": g["plays"][:4], "turns": 4}))
    upload(web, text=transcript(g))
    assert step(on) and only(web)["passed"] == 0 and [t for t, _ in asked] == ["videos"]      # the checks need no AI
    assert step(on)
    row, game_now = only(web), saved(on)
    assert row["passed"] == 1 and "rebuilt from 4 parts" in row["note"] and "read by big model" in row["note"]
    assert len(game_now["plays"]) == 36 and game_now["check"]["rebuilt"]["heard"] == 36 and "evidence" not in game_now["plays"][0]
    parts = [p for t, p in asked if "<part>" in p]
    assert len(parts) == 4 and "Jesse: unknown life; battlefield:" in parts[1] and "Misty Rainforest" in parts[1].split("<table>")[1].split("</table>")[0]
    assert "Jesse, then Gavin, then Prof" in parts[0] and not list(on.halves.iterdir()) and on.rebuilt_today() == 1
    assert not on.rebuild_next(on.config())                              # once is enough
    assert web.post("/api/videos/abcdefghijk/again").status_code == 200 and on.next_failed(on.config())["id"] == "abcdefghijk"


def test_a_failed_video_goes_on_after_a_limit(web, on, monkeypatch):  # noqa: F811
    g, asked = game(), []
    monkeypatch.setattr(rc, "SIZE", 4000)
    read = reader(g, asked)

    def ask(task, prompt, *more, **kw):
        if task == "videos": raise llm.Problem("answered with error 503")
        if len(asked) == 2 and not on.state["again_until"]: raise llm.Blocked("limit", time.time() + 99)
        return read(task, prompt, *more, **kw)
    monkeypatch.setattr(main.llm, "ask", ask)
    upload(web, text=transcript(g))
    step(on)
    assert only(web)["status"] == "failed"
    assert not on.rebuild_next(on.config()) and web.get("/api/videos").json()["again_blocked"] == "limit" and only(web)["status"] == "failed"
    monkeypatch.setattr(main.llm, "ask", read)
    on.resume()
    assert on.rebuild_next(on.config()) and only(web)["passed"] == 1 and len([1 for _, p in asked if "<part>" in p]) == 4      # no part was read twice
    assert on.rebuilt_today() == 1


def test_a_worse_result_changes_nothing(web, on, monkeypatch):  # noqa: F811
    g, asked = game(), []
    first = {**g, "winner": ""}
    monkeypatch.setattr(main.llm, "ask", reader(g, asked, forget=range(4, 34), first=first))
    upload(web, text=transcript(g))
    step(on)
    before = saved(on, "review")
    assert on.rebuild_next(on.config())
    assert "did not help" in only(web)["note"] and saved(on, "review") == before and only(web)["again"] == "done"
    assert sum("Your first answer for this part had only" in p for _, p in asked) >= 1


def test_what_the_checks_learned_needs_no_ai(web, on, monkeypatch):  # noqa: F811
    monkeypatch.setattr(main.llm, "ask", lambda *a, **kw: llm.Answer(fix() if "<findings>" in a[1] else {**game(), "winner": ""}, "m"))
    upload(web)
    step(on)
    record = saved(on, "review")
    on.write(on.review / "abcdefghijk.json", {**record, "winner": "Prof"})
    monkeypatch.setattr(main.llm, "ask", lambda *a, **kw: pytest.fail("asked the AI"))
    assert on.rebuild_next(on.config()) and only(web)["passed"] == 1 and on.rebuilt_today() == 0 and saved(on)["made"] == record["made"]


def nearly(web, on, monkeypatch, g, asked, **kw):  # noqa: F811
    """A game that has all its plays but no winner, and the model for what comes next."""
    first = {**g, "winner": ""}
    monkeypatch.setitem(v.DEFAULTS, "rebuilds", 0)
    monkeypatch.setattr(main.llm, "ask", reader(g, asked, first=first, **kw))
    upload(web, text=transcript(g) + " and so Prof wins this whole game")
    step(on)
    assert only(web)["passed"] == 0 and len(asked) == 1
    monkeypatch.setitem(v.DEFAULTS, "rebuilds", 3)


WINNER = {"winner": "Prof", "winner_evidence": "so Prof wins this whole game"}


def test_a_game_that_nearly_passes_takes_one_request(web, on, monkeypatch):  # noqa: F811
    g, asked = game(), []
    nearly(web, on, monkeypatch, g, asked, fix=fix(**WINNER))
    assert on.rebuild_next(on.config()) and [t for t, _ in asked] == ["videos", "rebuild"] and "winner unclear" in asked[1][1]
    row, now = only(web), saved(on)
    assert row["passed"] == 1 and "corrected where the checks found something" in row["note"] and "read by small model, corrected by big model" in row["note"]
    assert now["winner"] == "Prof" and now["check"]["rebuilt"]["parts"] == 0 and on.rebuilt_today() == 1 and not list(on.halves.iterdir())


def test_parts_follow_when_corrections_are_not_enough(web, on, monkeypatch):  # noqa: F811
    g, asked = game(), []
    nearly(web, on, monkeypatch, g, asked)                                 # the model corrects nothing
    read = main.llm.ask

    def ask(task, prompt, *a, **kw):
        if "<part>" in prompt and not on.state["again_until"]: raise llm.Blocked("limit", time.time() + 99)
        return read(task, prompt, *a, **kw)
    monkeypatch.setattr(main.llm, "ask", ask)
    assert not on.rebuild_next(on.config()) and len(asked) == 2 and on.rebuilt_today() == 1
    monkeypatch.setattr(main.llm, "ask", read)
    on.resume()
    assert on.rebuild_next(on.config())
    assert sum("<findings>" in p for _, p in asked[:3]) == 1 and "<part>" in asked[2][1]      # the corrections are not asked for again
    assert only(web)["passed"] == 1 and "rebuilt from 1 part" in only(web)["note"]


def test_forge_notes_are_asked_about(web, on, monkeypatch):  # noqa: F811
    g, asked = game(), []
    nearly(web, on, monkeypatch, g, asked, fix=fix(**WINNER))
    record = saved(on, "review")
    record["check"]["forge"] = {"checked": True, "problem": "Forge could not play 9 of 36 plays with what the list holds", "notes": ["turn 4, X: it is missing from the list"]}
    on.write(on.review / "abcdefghijk.json", record)
    assert on.rebuild_next(on.config()) and "had trouble here: turn 4, X" in asked[1][1]


def test_no_answer_costs_nothing(web, on, monkeypatch):  # noqa: F811
    def limit(*a, **kw):
        e = llm.Blocked("Google's free quota is used up", time.time() + 9999)
        e.daily = True
        raise e
    g, asked = game(), []
    first = {**g, "plays": g["plays"][:4], "turns": 4}
    monkeypatch.setattr(main.llm, "ask", reader(g, asked, first=first))
    upload(web, text=transcript(g))
    on.db.set_setting("videos", {"rebuilds": 0})
    step(on)
    on.db.set_setting("videos", {"rebuilds": 3})
    monkeypatch.setattr(main.llm, "ask", limit)
    assert not on.rebuild_next(on.config()) and on.rebuilt_today() == 0 and not list(on.halves.iterdir()) and on.scarce()
    on.resume()
    on.add({"id": "d" * 11, "title": "Game d"}, "waiting")               # one request for this one, several for a rebuild
    (on.texts / ("d" * 11 + ".txt")).write_text(GAME_TALK)
    monkeypatch.setattr(main.llm, "ask", reader(g, asked, first=first))
    on.db.set_setting("videos_shares", {**on.shares(), "read": 3, "rebuild": 1})
    waits = lambda: web.get("/api/videos").json()["rebuild_waits"]  # noqa: E731
    assert not on.rebuild_next(on.config()) and waits() == {"games": 1, "why": "readings", "readings": 1}
    on.db.set_setting("videos_shares", {**on.shares(), "read": 4})        # a quarter is for rebuilding
    assert waits()["why"] == "next" and on.next_failed(on.config()) and not on.first(on.config())
    on.db.set_setting("videos_shares", {**on.shares(), "read": 0})
    on.db.run("UPDATE videos SET again='asked' WHERE id='abcdefghijk'")
    assert waits()["why"] == "next"                                       # the person's wish skips the wait
    on.db.run("UPDATE videos SET again=NULL")
    on.db.set_setting("videos", {"rebuilds": 0})
    assert waits()["why"] == "off"
    on.db.set_setting("videos", {"rebuilds": 3})
    on.state.update(blocked="limit", until=time.time() + 99)              # and nothing waits for a model that can't be asked
    assert on.rebuild_next(on.config()) and on.rebuilt_today() == 1 and only(web)


def test_a_thin_answer_is_not_asked_for_twice(web, on, monkeypatch):  # noqa: F811
    g, asked = game(), []
    first = {**g, "plays": g["plays"][:4], "turns": 4}
    read = reader(g, asked, forget=range(4, 37), first=first)
    monkeypatch.setattr(main.llm, "ask", read)
    upload(web, text=transcript(g))
    step(on)
    asked.clear()

    def ask(task, prompt, *a, **kw):
        if "Your first answer for this part" in prompt: raise llm.Blocked("limit", time.time() + 99)
        return read(task, prompt, *a, **kw)
    monkeypatch.setattr(main.llm, "ask", ask)
    on.db.run("UPDATE videos SET again='asked'")
    assert not on.rebuild_next(on.config()) and len(asked) == 1
    on.resume()
    monkeypatch.setattr(main.llm, "ask", reader(g, asked, first=first))
    assert on.rebuild_next(on.config()) and only(web)["passed"] == 1
    assert sum("<part>" in p and "Your first answer" not in p and p.split("<part>")[1].startswith("\n[1:00]") for _, p in asked) == 1


def test_parts():
    text = "\n".join(f"line {i} " + "x" * 50 for i in range(2000))
    parts = rc.split(text)
    assert "".join(p for _, p in parts) == text and len(parts) == 4 and len(rc.split(text, *rc.FORMER)) == 7 and all(text.count(b + p) == 1 for b, p in parts)
    assert rc.split("short") == [("", "short")] and "".join(p for _, p in rc.split("y" * 50000)) == "y" * 50000


def test_joining():
    g, heard = game(), corrections.Transcript("so then Gavin casts his silver myr " + "blah " * 20)
    state = {**rc.begin(g), "plays": [dict(p) for p in g["plays"][:8]], "turns": 8}
    new = {**g["plays"][4], "turn": 1, "evidence": "then Gavin casts his silver myr"}
    twice, wrong = {**g["plays"][7], "evidence": "x"}, {**g["plays"][5], "turn": 2, "evidence": "he surely casts something green here"}
    a = {"game": "playing", "players": [], "winner": "Gavin", "winner_evidence": "Gavin wins it all today", "eliminated": []}
    rc.join(state, {**a, "plays": [twice]}, heard)
    assert len(state["plays"]) == 8
    state["plays"][-1]["seat"] = "Jesse"
    rc.join(state, {**a, "plays": [new, wrong]}, heard)
    assert [(p["turn"], p.get("basis"), p["sure"]) for p in state["plays"][8:]] == [(9, None, True), (10, "unproven", False)] and state["winner"] == "Prof"


def test_deduced_plays_are_marked_and_limited():
    g, t = game(), corrections.Transcript("blah " * 50)
    def ins(card, why="it attacks later"): return {**one("insert", 3, "", {**g["plays"][3], "cards": [card]}), "why": why}
    out, used = corrections.apply(g, fix(corrections=[ins("Silver Myr"), ins("Black Lotus"), ins("Forest"), ins("Silver Myr", "")]), t, rc.known_cards(g))
    assert used == 2 and [(p["cards"][0], p["basis"], p["sure"]) for p in out["plays"][3:5]] == [("Silver Myr", "deduced", False), ("Forest", "deduced", False)]
    assert corrections.apply(g, fix(corrections=[ins("Silver Myr")]), t)[1] == 0                  # the normal rounds never deduce
    for p in g["plays"][6:18]: p.update(basis="deduced", sure=False)
    check, _ = v.verify(g, all_decks())
    assert any("turns have no play" in x for x in check["problems"]) and any("only 24 plays" in x for x in check["problems"])
    assert not rc.doubts(g) and rc.doubts({"plays": g["plays"][6:20]})


def test_forge_is_asked(web, on, monkeypatch):  # noqa: F811
    r = rebuild.Rebuilder(main.matches, main.rebuilder.engine)
    record = {**rc.as_record(game()), "id": "x"}
    tried, replay, kept = r.trial("abc", record)
    assert replay and kept
    assert tried and not main.matches.rebuilt("abc")
    notes = [{"index": 1, "state": "failed", "frame": 3, "notes": ["Seat2 had none."]}, {"index": 2, "state": "adjusted", "frame": 4, "notes": ["X was tapped in the rebuilt game."]},
             {"index": 3, "state": "adjusted", "frame": 5, "notes": ["Y was not on the battlefield, so it was put there: the play that brought it is missing from the list."]}]
    found = rc.forge_findings({**tried, "report": {**tried["report"], "plays": notes}}, record)
    assert [(f["play"], f["worth"]) for f in found] == [(1, True), (3, False)] and "Seat2" not in found[0]["text"]


def test_cards_with_two_names_and_later_bans(monkeypatch):
    monkeypatch.setattr(v.dk, "lookup_cards", lambda names: [info("Garth One-Eye", colors="WUBRG")] if names == ["Garth the Reprint"] else [info(n, colors="WUBRG") for n in names if n in DECKS])
    g = game()
    g["players"][2]["commander"] = ["Garth the Reprint"]
    g["plays"].append({**g["plays"][5], "turn": 36, "action": "cast", "cards": ["Garth the Reprint"], "changes": [{"seat": "Prof", "card": "Garth the Reprint", "count": 1, "from": "command", "to": "battlefield", "token": False, "controller": ""}]})
    check, _ = v.verify(g, [])
    assert g["players"][2]["commander"] == ["Garth One-Eye"] and g["plays"][-1]["changes"][0]["card"] == "Garth One-Eye" and not any("commander" in x for x in check["problems"])
    crypt = {**info("Mana Crypt", colors=""), "legal": False}
    know = lambda n: crypt if n == "Mana Crypt" else info(n, colors="WUBRG")  # noqa: E731
    def big(day, card="Mana Crypt"):
        r = rc.as_record(game())
        r["tags"]["source"] = {"published": day}
        r["plays"][0].update(action="cast", cards=[card])
        return [e["title"] for e in judge.judge_video(r, know)["errors"] if "not legal" in e["title"]]
    assert big("2023-03-29") == big("") == big("2024-12-01") == [] and big("2026-01-01")


def test_the_gateway_gets_its_own_name(monkeypatch):
    names = []
    def ask(vendor, model, *a):
        names.append(model)
        if model == "reconstruction": raise llm.NoRule("no rule")
        return llm.Answer({}, "m")
    monkeypatch.setitem(main.llm.given, "gateway", "http://x:1/v1")
    monkeypatch.setattr(main.llm, "_ask", ask)
    monkeypatch.setattr(main.llm, "free_at", 0)
    main.llm.ask("rebuild", "p", {})
    main.llm.ask("videos", "p", {})
    assert names == ["reconstruction", "synthesis", "synthesis"]
    assert isinstance(llm._gateway_failure(400, '{"error":{"message":"could not auto resolve a provider for the request"}}', "u", "reconstruction"), llm.NoRule)


def test_nearly_empty_games_go_back_in_the_queue(web, on, monkeypatch):  # noqa: F811
    monkeypatch.setitem(v.DEFAULTS, "rebuilds", 0)
    g = game()
    monkeypatch.setattr(main.llm, "ask", lambda *a, **kw: llm.Answer({**game(), "plays": game()["plays"][:4], "turns": 4}, "weak"))
    upload(web, text=transcript(g))
    step(on)
    assert web.get("/api/videos").json()["nearly_empty"] == 1 and only(web)["status"] == "review"
    half = on.halves / "abcdefghijk.json"
    half.write_text("{}")
    assert on.nearly_empty() == [] and web.post("/api/videos/nearly-empty") and half.exists() and only(web)["status"] == "review"      # half rebuilt: that work is kept
    half.unlink()
    assert web.post("/api/videos/nearly-empty").status_code == 202
    assert only(web)["status"] == "waiting" and web.get("/api/videos").json()["nearly_empty"] == 0 and (on.texts / "abcdefghijk.txt").exists()
    monkeypatch.setattr(main.llm, "ask", lambda *a, **kw: llm.Answer(game(), "good"))
    step(on)
    assert only(web)["passed"] == 1


def test_a_slow_model_holds_up_nothing_else(web, on, monkeypatch):  # noqa: F811
    def slow(*a, **kw):
        asked.append(a[0])
        raise llm.Slow("gave no answer")
    asked = []
    monkeypatch.setattr(main.llm, "ask", slow)
    for i in "abcd":
        on.add({"id": i * 11, "title": "Game " + i}, "waiting" if i != "d" else "failed", manual=1)
        (on.texts / f"{i * 11}.txt").write_text(GAME_TALK)
    c = on.config()
    assert on.rebuild_next(c) and not on.rebuild_next(c) and on.state["again_blocked"] is None      # it waits, by itself
    assert on.read_next(c) and on.read_next(c) and not on.read_next(c)                              # the third time in a row all of them wait
    assert "3 times in a row" in web.get("/api/videos").json()["blocked"] and on.state["again_until"] == 0
    on.resume()
    assert on.next_failed(c) and on.read_next(c)


def test_reading_goes_on_next_to_a_rebuild(web, on, monkeypatch):  # noqa: F811
    gate, seen = threading.Event(), threading.Event()

    def ask(task, prompt, *a, **kw):
        if task == "videos": return llm.Answer(fix() if "<findings>" in prompt else game(), "m")
        seen.set()
        gate.wait(10)
        raise llm.Slow("gave no answer")
    monkeypatch.setattr(main.llm, "ask", ask)
    on.add({"id": "d" * 11, "title": "Slow one"}, "failed", manual=1)
    (on.texts / ("d" * 11 + ".txt")).write_text(GAME_TALK)
    t = threading.Thread(target=v.Videos.step, args=(on, "rebuild"))
    t.start()
    assert seen.wait(5)
    upload(web)
    for kind in ("fetch", "read", "check"): v.Videos.step(on, kind)
    rows = {r["id"][0]: r for r in web.get("/api/videos/list").json()}
    now = web.get("/api/videos").json()
    assert rows["a"]["passed"] == 1 and rows["d"]["status"] == "working" and rows["d"]["stage"].startswith("Reading it again") and [w["title"] for w in now["work"] if w["kind"] == "rebuild"] == ["Slow one"]
    gate.set()
    t.join(5)
    assert web.get("/api/videos").json()["work"] == []
