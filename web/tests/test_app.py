import json
import os
import shutil
import tempfile
import threading
import time

import httpx
import pytest

from tests import fake_engine

server = fake_engine.serve(0)
threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ.update(DB_PATH=tempfile.mkdtemp() + "/t.db", ENGINE_URL=f"http://127.0.0.1:{server.server_port}")

from fastapi.testclient import TestClient  # noqa: E402

from app import decks as dk, main  # noqa: E402
from app.agent import TOOLS  # noqa: E402
from app.stats import by_players, stand_ins, summarize, wilson  # noqa: E402

LIST = "Commander\n1 Hylda of the Icy Crown\n\nDeck\n1x Sol Ring (C21) 263\n98 Island\n"


@pytest.fixture(scope="module")
def web():
    main.match_judge.start = main.rebuilder.start = lambda: None      # tests that need scores or rebuilt games ask for them
    main.videos.start = lambda: setattr(main.videos, "closing", False)      # and the ones about videos do each step themselves
    main.sync.start = lambda: None      # the daily sync would ask the real Archidekt, or run into a test with the pauses taken out
    with TestClient(main.app) as c:
        # every test file enters the app again, but the loops of the first time never stop: two runners would play each game twice
        main.runner.start = main.library.start = lambda: None
        yield c


def add(web, name, text=LIST, **kw):
    r = web.post("/api/decks", json={"name": name, "text": text, "mine": True, **kw})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def wait(web, run_id):
    for _ in range(200):
        r = web.get(f"/api/runs/{run_id}").json()
        if r["status"] not in ("preparing", "running"):
            return r
        main.runner.wake.set()
        time.sleep(.05)
    raise AssertionError("run did not finish: " + json.dumps(r)[:500])


def test_text_list():
    d = dk.parse_text(LIST, "x")
    assert [(c["name"], c["qty"], c["commander"]) for c in d["cards"]] == [
        ("Hylda of the Icy Crown", 1, True), ("Sol Ring", 1, False), ("Island", 98, False)]
    assert dk.problems(d["cards"]) == []
    d = dk.parse_text("1 Tymna the Weaver\n1 Thrasios, Triton Hero\n2 Forest", "p", "Tymna the Weaver + Thrasios, Triton Hero")
    assert sum(c["commander"] for c in d["cards"]) == 2
    with pytest.raises(dk.DeckError):
        dk.parse_text("1 Sol Ring", "x")


def test_archidekt_categories():
    def row(name, cats, layout="normal", types=("Creature",)):
        return {"quantity": 1, "categories": cats, "deletedAt": None, "card": {"uid": "u", "oracleCard": {
            "name": name, "layout": layout, "types": list(types), "colorIdentity": ["Blue"]}}}
    d = dk.parse_archidekt({"id": 7, "name": "D", "edhBracket": 3, "owner": {"username": "x"}, "categories": [
        {"name": "Commander", "includedInDeck": True, "isPremier": True},
        {"name": "Maybeboard", "includedInDeck": False, "isPremier": False}],
        "cards": [row("Boss", ["Commander"]), row("Maybe", ["Maybeboard"]), row("Fire // Ice", ["Burn"], "split"),
                  row("Front // Back", ["Ramp"], "transform", ("Artifact", "Land"))]})
    assert [c["name"] for c in d["cards"]] == ["Boss", "Fire // Ice", "Front // Back"]
    dck = dk.to_dck("D/../x", d["cards"])
    assert "[Commander]\n1 Boss\n[Main]\n1 Fire // Ice\n1 Front\n" in dck and "/.." not in dck


def test_sync_filters_strangers_and_archives(monkeypatch):
    monkeypatch.setattr(main.sync, "sync_collection", lambda: None)      # every sync starts it in the background, where it outlives this test
    main.db.set_setting("username", "me")
    pages = {"list": [{"id": 1, "updatedAt": "a", "deckFormat": 3, "owner": {"username": "Me"}},
                      {"id": 2, "updatedAt": "a", "deckFormat": 3, "owner": {"username": "stranger"}},
                      {"id": 3, "updatedAt": "a", "deckFormat": 1, "owner": {"username": "me"}}]}

    def fake(url, what, params=None, attempts=3):
        if "/v3/" in url:
            return {"results": pages["list"], "next": None}
        i = int(url.rstrip("/").split("/")[-1])
        return {"id": i, "name": f"D{i}", "updatedAt": "a", "owner": {"username": "me"}, "categories": [],
                "cards": [{"quantity": 1, "categories": ["Commander"], "card": {"uid": None, "oracleCard": {"name": "Boss", "types": ["Creature"]}}}]}
    monkeypatch.setattr(dk, "fetch_json", fake)
    monkeypatch.setattr("app.sync.time.sleep", lambda s: None)

    def live():
        return [d["name"] for d in main.db.all("SELECT name FROM decks WHERE source='archidekt' AND archived=0")]
    main.sync.sync()
    assert main.sync.state["error"] is None and live() == ["D1"]
    pages["list"][0]["theorycrafted"] = True      # flagged later, nothing else changed
    main.sync.sync()
    assert main.db.one("SELECT theorycrafted t FROM decks WHERE source_id='1'")["t"] == 1
    pages["list"] = [{"id": 4, "updatedAt": "a", "deckFormat": 3, "owner": {"username": "me"}}]
    main.sync.sync()
    assert live() == ["D4"]


def test_run_rotates_seats_and_counts(web):
    ids = [add(web, f"Deck {i}") for i in range(4)]
    run = web.post("/api/runs", json={"deck_id": ids[0], "games": 12, "opponents": ids[1:], "ai": "heuristic", "opponent_ai": "mc"}).json()
    r = wait(web, run["id"])
    assert r["status"] == "done" and r["finished"] == 12
    assert [g["hero"] for g in r["game_list"]] == [0, 1, 2, 3] * 3
    assert all(g["seats"][g["hero"]] == {"name": "Deck 0", "ai": "heuristic", "bracket": None} for g in r["game_list"])
    d = web.get(f"/api/decks/{ids[0]}").json()
    assert d["stats"]["games"] + d["stats"]["timed_out"] == 12
    assert "Fake game" in web.get(f"/api/games/{r['game_list'][0]['id']}/log").text


def test_card_forge_lacks(web):
    ids = [add(web, f"Deck {i}") for i in range(4)]
    odd = add(web, "Odd", LIST.replace("Sol Ring (C21) 263", "Card Forge Lacks"))
    body = {"deck_id": odd, "games": 1, "opponents": ids[1:], "ai": "mc", "opponent_ai": "mc"}
    r = wait(web, web.post("/api/runs", json=body).json()["id"])
    assert r["status"] == "failed" and "Card Forge Lacks" in r["note"]
    r = wait(web, web.post("/api/runs", json={**body, "substitute": True}).json()["id"])
    assert r["status"] == "done" and "Replaced" in r["note"]


def test_stop_and_delete(web):
    ids = [add(web, f"Deck {i}") for i in range(4)]
    run = web.post("/api/runs", json={"deck_id": ids[0], "games": 500, "opponents": ids[1:], "ai": "mc", "opponent_ai": "mc"}).json()["id"]
    web.post(f"/api/runs/{run}/stop")
    time.sleep(.5)
    r = web.get(f"/api/runs/{run}").json()
    assert r["status"] == "stopped" and not any(g["status"] in ("waiting", "sent") for g in r["game_list"])
    web.delete(f"/api/runs/{run}")
    assert web.get(f"/api/runs/{run}").status_code == 404


def test_bad_deck_is_refused(web):
    short = add(web, "Short", "Commander\n1 Boss\nDeck\n5 Island")
    r = web.post("/api/runs", json={"deck_id": short, "ai": "mc", "opponent_ai": "mc"})
    assert r.status_code == 400 and "6 cards" in r.json()["detail"]


def test_password(web, monkeypatch):
    monkeypatch.setattr(main, "PASSWORD", "s3cret")
    assert web.get("/api/decks").status_code == 401
    assert web.get("/healthz").status_code == 200
    assert web.get("/api/decks", auth=("me", "s3cret")).status_code == 200


def test_stats():
    lo, hi = wilson(25, 100)
    assert .17 < lo < .18 and .34 < hi < .35
    g = [{"status": "done", "hero": 1, "result": json.dumps({"winner": 1, "turns": 30, "timed_out": False, "seats": [{}, {"own_turns": 8, "mana_screw": True}, {}, {}]})},
         {"status": "done", "hero": 0, "result": json.dumps({"winner": None, "turns": 30, "timed_out": True})},
         {"status": "failed", "hero": 0, "result": None}]
    s = summarize(g)
    assert (s["games"], s["wins"], s["timed_out"], s["failed"]) == (1, 1, 1, 1)
    assert (s["win_turn"], s["screw"], s["flood"]) == (8, 1.0, None)


def test_edhrec_shape():
    data = {"deck": {"commander": ["Boss"], "cards": {"Artifact": [["Sol Ring", 1]], "Basic": [["Island", 98]]}},
            "container": {"json_dict": {"card": {"color_identity": ["U"]}}}}
    d = dk.parse_edhrec(data, "boss", 3)
    assert dk.problems(d["cards"]) == [] and d["cards"][0] == {
        "name": "Boss", "qty": 1, "commander": True, "type": "Creature", "colors": "U", "layout": None, "uid": None}
    with pytest.raises(dk.DeckError):
        dk.parse_edhrec({"deck": None}, "boss", 3)


def test_bracket_estimate():
    def cards(n):
        return [{"name": str(i), "qty": 1, "game_changer": i < n} for i in range(9)]
    assert [dk.estimate_bracket(cards(n)) for n in (0, 1, 3, 4)] == [2, 3, 3, 4]
    assert dk.estimate_bracket([{"name": "x", "qty": 1}]) is None


def info(name, **kw):
    return {"name": name, "uid": None, "layout": "normal", "type": "Artifact", "type_line": "Artifact", "colors": "", "cmc": 2,
            "mana": "{2}", "text": "Draw a card.", "power": None, "toughness": None, "price": 1.5, "game_changer": False, "legal": True, "tags": [], **kw}


@pytest.fixture
def claude(web, monkeypatch):
    from tests import fake_claude
    api = fake_claude.serve(0)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    monkeypatch.setattr(main.agent, "env", {"CLAUDE_CODE_OAUTH_TOKEN": "plan", "ANTHROPIC_API_KEY": "", "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{api.server_port}",
                                             "NO_PROXY": "127.0.0.1"})
    monkeypatch.setattr(dk, "lookup_cards", lambda names: [])
    main.db.save_cards([info("Hylda of the Icy Crown", colors="WU", type="Creature", type_line="Legendary Creature"), info("Sol Ring"),
                        info("Island", type="Land", type_line="Basic Land - Island"), info("Mind Stone"), info("Goblin", colors="R"), info("Front // Back")])
    main.db.run("INSERT OR REPLACE INTO owned VALUES('Mind Stone', 'me', 2)")
    fake_claude.REQUESTS.clear()
    yield fake_claude
    api.shutdown()


def finished_chat(web, deck):
    for _ in range(400):
        c = web.get(f"/api/decks/{deck}/chat").json()
        if not c["busy"]:
            return c
        time.sleep(.05)
    raise AssertionError("chat did not finish")


def test_chat_records_suggestions(web, claude):
    deck = add(web, "Chat deck")
    claude.SCRIPT[:] = [claude.tool("suggest_changes", {"changes": [
        {"add": "Mind Stone", "cut": "Sol Ring", "reason": "ok"}, {"add": "Goblin", "cut": "Island", "reason": "off color"},
        {"add": "Unknown", "reason": "no"}, {"add": "Front", "cut": "Forest", "reason": "not in deck"}]}), claude.text("Done, see [[Mind Stone]]."), claude.text("Again")]
    assert web.post(f"/api/decks/{deck}/chat", json={"text": "help"}).status_code == 202
    c = finished_chat(web, deck)
    assert c["error"] is None and [m["text"] for m in c["messages"]] == ["help", "", "Done, see [[Mind Stone]]."]
    result = json.dumps(claude.REQUESTS[1]["messages"][-1])
    assert result.count("Recorded") == 1 and "color identity" in result and "no card named" in result and "not in the deck" in result
    s = web.get(f"/api/decks/{deck}").json()["suggestions"]
    assert [(x["add_card"], x["cut_card"], x["owned"], x["applied"]) for x in s] == [("Mind Stone", "Sol Ring", 2, False)]
    web.post(f"/api/suggestions/{s[0]['id']}", json={"status": "accepted"})
    assert web.get(f"/api/decks/{deck}").json()["suggestions"][0]["status"] == "accepted"
    assert c["usage"]["five_hour"]["utilization"] == .12
    # Claude gets this app's tools only, on the plan, and remembers the chat
    assert claude.REQUESTS[0]["auth"] == "Bearer plan" and not claude.REQUESTS[0]["key"]
    assert {t["name"] for t in claude.REQUESTS[0]["tools"]} == {"mcp__app__" + n for n in TOOLS}
    web.post(f"/api/decks/{deck}/chat", json={"text": "more"})
    finished_chat(web, deck)
    assert "help" in json.dumps(claude.REQUESTS[2]["messages"][0]) and len(claude.REQUESTS[2]["messages"]) > len(claude.REQUESTS[1]["messages"])
    web.post(f"/api/decks/{deck}/chat/new")
    assert web.get(f"/api/decks/{deck}/chat").json()["messages"] == []


def test_chat_problems(web, claude):
    deck = add(web, "Problem deck")

    def answer(script):
        claude.SCRIPT[:] = [script]
        assert web.post(f"/api/decks/{deck}/chat", json={"text": "x"}).status_code == 202
        return finished_chat(web, deck)
    assert "limit is used up. It resets on" in answer(("rate_limit_error", 429))["error"]
    assert "sign-in" in answer(("authentication_error", 401))["error"]
    # a lost transcript is retold from what the app shows
    shutil.rmtree(main.agent.home)
    assert answer(claude.text("fine"))["error"] is None
    assert "earlier_chat" in json.dumps(claude.REQUESTS[-1]["messages"])


def test_chat_stop(web, claude):
    deck = add(web, "Stop deck")
    claude.SCRIPT[:] = [([], "slow"), claude.text("back")]
    web.post(f"/api/decks/{deck}/chat", json={"text": "x"})
    while not claude.REQUESTS:
        time.sleep(.05)
    web.post(f"/api/decks/{deck}/chat/stop")
    assert finished_chat(web, deck)["error"] is None
    web.post(f"/api/decks/{deck}/chat", json={"text": "y"})
    assert finished_chat(web, deck)["messages"][-1]["text"] == "back"


def test_chat_model_choice(web, claude):
    deck = add(web, "Model deck")
    assert web.put("/api/chat/model", json={"model": "nope"}).status_code == 400
    assert web.get(f"/api/decks/{deck}/chat").json()["model"] == "claude-sonnet-5-6"
    web.put("/api/chat/model", json={"model": "claude-haiku-5-5"})
    claude.SCRIPT[:] = [claude.text("hi")]
    web.post(f"/api/decks/{deck}/chat", json={"text": "x"})
    assert finished_chat(web, deck)["error"] is None and claude.REQUESTS[-1]["model"] == "claude-haiku-5-5"


def test_credentials(monkeypatch):
    from app.agent import credentials
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "")
    assert credentials()["ANTHROPIC_API_KEY"] == "k"
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "t")
    assert credentials() == {"CLAUDE_CODE_OAUTH_TOKEN": "t", "ANTHROPIC_API_KEY": ""}


def test_agent_tools(web, claude):
    from app.agent import ToolBox
    box = ToolBox(main.db, add(web, "Tools deck"))
    add(web, "Uses it", LIST.replace("Sol Ring (C21) 263", "Mind Stone"))
    for name in ("view_deck", "playtest_results", "list_suggestions"):
        out, bad = box.call(name, {})
        assert not bad, out
    out, bad = box.call("search_collection", {"text": "draw", "max_mana_value": 3})
    assert not bad and "owns 2" in out and "in use in: Uses it" in out
    assert box.call("search_collection", {"limit": "x"})[1] and box.call("nope", {})[1]


def test_chat_without_key(web):
    deck = add(web, "No key")
    if main.agent.env is None:
        assert web.post(f"/api/decks/{deck}/chat", json={"text": "hi"}).status_code == 400


def test_results_by_player():
    def game(ai, winner, fallbacks):
        seats = [{"ai_decisions": 10, "ai_fallbacks": fallbacks, "ai_problem": "late"}, {}, {}, {}]
        return {"status": "done", "hero": 0, "ai": ai, "opponent_ai": "heuristic", "result": json.dumps({"winner": winner, "seats": seats})}
    games = [game("mine", 0, 5), game("mine", 1, 5), game("good", 0, 1)]
    assert [(p["ai"], p["games"], p["wins"]) for p in by_players(games)] == [("mine", 2, 1), ("good", 1, 1)]
    assert stand_ins(games) == [{"ai": "mine", "share": 0.5, "problem": "late"}]


def entry(i, owner, **kw):
    return {"id": i, "name": f"D{i}", "updatedAt": "a", "deckFormat": 3, "owner": {"username": owner, "id": 9}, **kw}


def collections_read():
    """Waits for the collections that earlier steps still read in the background, or they would run on into the next test."""
    until = time.time() + 20
    while main.sync.lock.locked() or any(n in t.name for t in threading.enumerate() for n in ("(sync)", "(sync_collection)")):
        assert time.time() < until
        time.sleep(.01)


def test_archidekt_users(web, monkeypatch):
    lists = {"me": [entry(4, "me")], "ana": [entry(21, "Ana"), entry(22, "Ana"), entry(23, "Ana")]}
    pages = []

    def fake(url, what, params=None, attempts=3):
        params = params or {}
        if url.endswith("/api/users/"):
            return {"results": [{"id": 9, "username": "Ana"}] if params["username"].lower() == "ana" else []}
        if "/v3/" in url:
            return {"results": lists[params["ownerUsername"].lower()], "next": None}
        if "/collection/" in url:
            pages.append(url)
            card = {"uid": "u", "oracleCard": {"name": "Rhystic Study", "types": ["Enchantment"]}}
            return {"count": 2, "next": params["page"] == 1, "results": [{"quantity": 1, "card": card}]}
        i = int(url.rstrip("/").split("/")[-1])
        return {"id": i, "name": f"D{i}", "updatedAt": "a", "owner": {"username": "Ana" if 20 < i < 30 else "me"}, "categories": [],
                "cards": [{"quantity": 1, "categories": ["Commander"], "card": {"uid": None, "oracleCard": {"name": "Boss", "types": ["Creature"]}}}]}
    monkeypatch.setattr(dk, "fetch_json", fake)
    monkeypatch.setattr("app.sync.time.sleep", lambda s: None)
    monkeypatch.setattr(main.sync, "trigger", main.sync.sync)
    path = "/api/archidekt/users/Ana"

    def until(check):
        for _ in range(200):
            if check():
                return True
            threading.Event().wait(.02)

    def decks():
        return sorted(d["name"] for d in web.get("/api/decks").json() if d["owner"] == "Ana")
    assert web.post("/api/archidekt/users", json={"username": "nobody"}).status_code == 400
    assert web.post("/api/archidekt/users", json={"username": "https://archidekt.com/u/ana"}).json() == {"name": "Ana", "me": False}
    assert web.post("/api/archidekt/users", json={"username": "ana"}).status_code == 400 and decks() == []
    offer = web.get(path + "/decks").json()
    assert [(d["name"], d["picked"]) for d in offer["decks"]] == [("D21", False), ("D22", False), ("D23", False)] and not offer["follow"]

    web.put(path, json={"picks": ["21", "22"]})
    assert until(lambda: decks() == ["D21", "D22"]), decks()
    deck = next(d for d in web.get("/api/decks").json() if d["name"] == "D22")
    assert deck["kind"] == "other"
    web.delete(f"/api/decks/{deck['id']}")          # removed by hand: stays away
    lists["ana"].append(entry(24, "Ana"))
    main.sync.sync()
    assert until(lambda: decks() == ["D21"]), decks()
    web.put(path, json={"follow": True})            # only decks that appear later
    lists["ana"].append(entry(25, "Ana"))
    main.sync.sync()
    assert until(lambda: decks() == ["D21", "D25"]), decks()

    web.put(path, json={"collection": True})
    both = [{"user": "Ana", "qty": 2}, {"user": "me", "qty": 2}]
    assert until(lambda: main.db.owners("Rhystic Study") == both)
    assert web.get("/api/card?name=Rhystic Study").json()["owners"] == both
    web.put(path, json={"collection": False})
    assert main.db.owners("Rhystic Study") == both[1:]
    assert web.delete(path).status_code == 200 and decks() == []
    assert [u["name"] for u in web.get("/api/archidekt/users").json()] == ["me"]

    monkeypatch.setattr(main.sync, "given", ["nobody", "ana"])      # named by the stack
    main.sync.add_given()
    main.sync.add_given()
    assert [u["name"] for u in web.get("/api/archidekt/users").json()] == ["me", "Ana"]
    assert "ARCHIDEKT_USERS" in web.delete(path).json()["detail"]
    monkeypatch.setattr(main.sync, "given", [])
    assert web.delete(path).status_code == 200
    collections_read()


def test_collection_failure_is_kept_and_tried_again(web, monkeypatch):
    calls, timers = [], []

    def broken(user_id, progress):
        calls.append(user_id)
        raise dk.DeckError("Archidekt is down")
    monkeypatch.setattr(dk, "archidekt_collection", broken)
    monkeypatch.setattr("app.sync.threading.Timer", lambda s, f: timers.append(s) or threading.Thread(target=lambda: None))
    main.db.run("INSERT OR REPLACE INTO owned VALUES('Opt','me',3)")
    main.sync.edit("me", lambda u: u.update(id=5, collection=True, collected=None))
    main.sync.sync_collection(["me"])
    u = web.get("/api/archidekt/users").json()[0]
    assert u["collection_error"] == "Archidekt is down" and main.db.owned("Opt") == 3 and timers == [300] and calls == [5]
    monkeypatch.setattr(dk, "archidekt_collection", lambda i, p: ({"Opt": 1}, []))
    main.sync.sync_collection()
    assert web.get("/api/archidekt/users").json()[0]["collection_error"] is None and main.db.owned("Opt") == 1


def test_a_failed_collection_is_not_read_twice_in_a_row(tmp_path, monkeypatch):
    from app.db import DB
    from app.sync import Sync, new_user
    db, calls, timers = DB(str(tmp_path / "t.db")), [], []
    db.set_setting("users", [new_user("me", 5, True)])
    sync, reading, go_on = Sync(db), threading.Event(), threading.Event()

    def broken(user_id, progress):
        calls.append(user_id)
        reading.set()
        assert go_on.wait(10)
        raise dk.DeckError("Archidekt is down")
    monkeypatch.setattr(dk, "archidekt_collection", broken)
    monkeypatch.setattr("app.sync.threading.Timer", lambda s, f: timers.append(s) or threading.Thread(target=lambda: None))
    waiting = threading.Event()

    class Turn:         # tells when the second call has come as far as waiting for the first
        lock = sync.reading

        def __enter__(self):
            if reading.is_set():
                waiting.set()
            self.lock.acquire()

        def __exit__(self, *_):
            self.lock.release()
    sync.reading = Turn()
    both = [threading.Thread(target=sync.sync_collection) for _ in range(2)]
    both[0].start()
    assert reading.wait(10)
    both[1].start()
    assert waiting.wait(10)
    go_on.set()
    for t in both:
        t.join(10)
    assert calls == [5] and timers == [300]
    sync.sync_collection()          # asked for afterwards, so it is read
    assert calls == [5, 5] and timers == [300, 1800]


def test_old_database_keeps_its_collection(tmp_path):
    import sqlite3
    from app.db import DB
    con = sqlite3.connect(tmp_path / "old.db")
    con.executescript("CREATE TABLE collection(name TEXT PRIMARY KEY COLLATE NOCASE, qty INTEGER NOT NULL); INSERT INTO collection VALUES('Opt',2);"
                      "CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT); INSERT INTO settings VALUES('username','\"me\"');")
    con.close()
    for _ in range(2):
        db = DB(tmp_path / "old.db")
        assert db.owned("opt") == 2 and db.owners("Opt") == [{"user": "me", "qty": 2}]


def test_opponents_with_an_engine_that_cannot_say(web, monkeypatch):
    hero = add(web, "Hero")
    monkeypatch.setattr(dk, "edhrec_popular", lambda *a: [f"o{n}" for n in range(8)])
    monkeypatch.setattr(dk, "game_changers", lambda: set())
    monkeypatch.setattr(main.runner, "changers", None)
    monkeypatch.setattr(main.runner, "popular", None)
    monkeypatch.setattr(main.runner, "fetch_average", lambda slug, bracket: add(web, slug))
    real = main.runner.engine.check
    monkeypatch.setattr(main.runner.engine, "check", lambda *a: (real(*a)[0], None))
    main.runner.checked.clear()
    body = {"deck_id": hero, "games": 1, "bracket": 2, "ai": "mc", "opponent_ai": "mc"}
    r = wait_long(web, web.post("/api/runs", json=body).json()["id"])
    assert r["status"] == "done" and "Update the engine" in r["note"], r
    main.runner.checked.clear()


def wait_long(web, run_id):
    for _ in range(1500):
        r = web.get(f"/api/runs/{run_id}").json()
        if r["status"] not in ("preparing", "running"):
            break
        main.runner.wake.set()
        threading.Event().wait(.02)
    return r


def test_random_opponents_differ_and_fit_the_bracket(web, monkeypatch):
    asked = []

    def average(slug, bracket=None):
        asked.append(slug)
        n = int(slug[1:])
        if n == 1:
            raise dk.Missing("none")
        extra = {4: "Ghostway", 5: "Card Forge Lacks"}.get(n, "Opt")
        cards = [{"name": slug, "qty": 1, "commander": True, "type": "Creature", "colors": "U"},
                 {"name": "Rhystic Study" if n == 2 else extra, "qty": 1, "commander": False, "type": "Other", "colors": ""},
                 {"name": "Island", "qty": 98, "commander": False, "type": "Land", "colors": ""}]
        return dk.finish({"source": "edhrec", "source_id": f"{slug}/{bracket}", "name": slug, "samples": 5 if n == 3 else 500,
                          "owner": "EDHREC average", "art": None, "bracket": bracket, "updated": None}, cards)
    monkeypatch.setattr(dk, "edhrec_popular", lambda: [f"c{n}" for n in range(1, 22)])
    monkeypatch.setattr(dk, "game_changers", lambda: {"Rhystic Study"})
    monkeypatch.setattr(dk, "edhrec_deck", average)
    monkeypatch.setattr(main.runner, "popular", None)
    monkeypatch.setattr("app.runner.time.sleep", lambda s: None)
    hero = add(web, "Random hero")
    body = {"deck_id": hero, "games": 4, "bracket": 2, "ai": "mc", "opponent_ai": "mc"}

    def rivals():
        r = web.post("/api/runs", json=body).json()["id"]
        for _ in range(400):
            run = web.get(f"/api/runs/{r}").json()
            if run["status"] not in ("preparing", "running"):
                break
            main.runner.wake.set()
            threading.Event().wait(.02)
        assert run["status"] == "done", run
        assert run["note"] is None
        return [s for g in run["game_list"] for i, s in enumerate(g["seats"]) if i != g["hero"]]
    first = rivals()
    names = [s["name"] for s in first]
    assert len(set(names)) == 12 and not {"c1", "c2", "c3", "c4", "c5"} & set(names) and {s["bracket"] for s in first} == {2}
    second = [s["name"] for s in rivals()]
    assert len(set(second) - set(names)) == 4 and len(asked) == len(set(asked)) == 21      # the four not met yet, nothing fetched twice
    assert not [d for d in web.get("/api/decks").json() if d["name"] in names]
    seats = json.loads(main.db.one("SELECT seats FROM games ORDER BY id DESC LIMIT 1")["seats"])
    assert all(s["ai_knows"] == 100 and s["ai_weak"] == [] for s in seats)
    body["games"] = 20
    r = wait_long(web, web.post("/api/runs", json=body).json()["id"])
    assert r["status"] == "done" and r["note"].startswith("Only 16 bracket 2 EDHREC decks")


def test_own_bracket(web, monkeypatch):
    monkeypatch.setattr(dk, "lookup_cards", lambda names: [])
    deck = add(web, "Bracketed")
    assert web.put(f"/api/decks/{deck}/bracket", json={"bracket": 4}).status_code == 200
    assert web.get(f"/api/decks/{deck}").json()["my_bracket"] == 4
    assert web.put(f"/api/decks/{deck}/bracket", json={"bracket": 9}).status_code == 422


def test_random_opponents_of_older_versions_leave_the_list(tmp_path):
    from app.db import DB
    db = DB(tmp_path / "o.db")
    cards = [{"name": "Boss", "qty": 1, "commander": True}]
    drawn, added = (db.save_deck(dk.finish({"source": "edhrec", "source_id": n, "name": n}, cards), "edhrec") for n in ("drawn", "added"))
    run = db.run("INSERT INTO runs(deck_id,snapshot,created,games,ai,opponent_ai,opponents,seed,status) VALUES(?,'',0,1,'','','{\"mode\":\"random\"}',1,'done')", added)
    db.run("INSERT INTO games(run_id,idx,seed,hero,seats,status) VALUES(?,0,1,0,?,'done')", run, json.dumps([{"deck_id": drawn}]))
    db.run("DELETE FROM settings")
    db = DB(tmp_path / "o.db")
    assert [d["kind"] for d in db.all("SELECT kind FROM decks ORDER BY id")] == ["pool", "edhrec"]


def test_how_much_the_ai_can_play(web, monkeypatch):
    monkeypatch.setattr(dk, "lookup_cards", lambda names: [])
    deck = add(web, "Weak", LIST.replace("Sol Ring (C21) 263", "Ghostway").replace("98 Island", "97 Island\n1 Card Forge Lacks"))
    d = web.get(f"/api/decks/{deck}").json()
    assert d["ai"] == {"knows": 98, "weak": ["Ghostway"], "lacks": ["Card Forge Lacks"], "commander": []}
    led = add(web, "Led badly", LIST.replace("Hylda of the Icy Crown", "Ghostway"))
    assert web.get(f"/api/decks/{led}").json()["ai"]["commander"] == ["Ghostway"]
    assert [c["name"] for c in d["cards"] if c["weak"]] == ["Ghostway"] and [c["name"] for c in d["cards"] if c["lacks"]] == ["Card Forge Lacks"]
    assert next(x for x in web.get("/api/decks").json() if x["id"] == deck)["ai"]["knows"] == 98
    asked = []
    for answer in ({"unsupported": []}, None):        # an older engine, no engine
        main.runner.checked.clear()

        def post(url, **k):
            asked.append(answer)
            if not answer:
                raise httpx.ConnectError("off")
            return httpx.Response(200, json=answer, request=httpx.Request("POST", "http://x"))
        monkeypatch.setattr(main.runner.engine.http, "post", post)
        d = web.get(f"/api/decks/{deck}").json()
        assert d["ai"] is None and not any(c["weak"] for c in d["cards"])
    web.get("/api/decks")
    assert asked.count(None) == 1       # a silent engine is not asked again for every deck
    main.runner.silent = 0
    main.runner.checked.clear()
