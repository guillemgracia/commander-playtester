import base64
import io
import json
import threading
import time
import zipfile
from pathlib import Path

import pytest

from app import corrections, decks as dk, llm, stack, videos as v
from tests.test_app import claude, info, main, web  # noqa: F401

DECKS = {"Omnath, Locus of Creation": ["Misty Rainforest", "Forest", "Arbor Elf", "Island", "Harabaz Druid"],
         "Brudiclad, Telchor Engineer": ["Silverbluff Bridge", "Silver Myr", "Island"],
         "Garth One-Eye": ["Windswept Heath", "Savannah", "Underground Sea", "Rampant Growth"]}


def deck(commander, i):
    cards = [{"name": n, "qty": 1 if n == commander else 40, "commander": n == commander, "game_changer": False, "type": "Sorcery" if n == "Rampant Growth" else "Land"} for n in [commander, *DECKS[commander]]]
    return {"source_id": str(i), "name": commander, "bracket": 4 if i == 0 else None, "cards": cards}


def game(plays=None):
    names = ["Jesse", "Gavin", "Prof"]
    turns = [("Jesse", "land", "Misty Rainforest"), ("Gavin", "land", "Silverbluff Bridge"), ("Prof", "land", "Windswept Heath"),
             ("Jesse", "cast", "Harabas Druid"), ("Gavin", "cast", "Silver Myr"), ("Prof", "cast", "Rampant Growth")] * 6
    plays = plays or [{"turn": i + 1, "seat": s, "action": a, "cards": [c], "text": "", "sure": True, "changes": [], "life": []} for i, (s, a, c) in enumerate(turns)]
    return {"is_commander_game": True, "why": "", "winner": "Prof", "turns": 36, "plays": plays,
            "players": [{"name": n, "commander": [c]} for n, c in zip(names, DECKS)],
            "eliminated": [{"seat": "Gavin", "turn": 36}, {"seat": "Jesse", "turn": 36}]}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(v.dk, "lookup_cards", lambda names: [info(n, colors="WUBRG") for n in names if n in DECKS])


def all_decks():
    return [deck(c, i) for i, c in enumerate(DECKS)]


def test_a_sound_game_is_verified_and_misspelled_cards_are_fixed():
    g = game()
    check, _ = v.verify(g, all_decks())
    assert check == {"status": "verified", "plays_ok": 1.0, "problems": [], "decklists": 3}
    assert g["plays"][3]["cards"] == ["Harabaz Druid"]


def test_moves_are_completed_and_cleaned():
    g = game()
    move = {"seat": "Gavin", "card": "Goblin Token", "count": 2, "from": "none", "to": "battlefield", "token": True, "controller": "Nobody"}
    g["plays"][3]["changes"] = [{**move, "seat": "Jesse", "card": "Harabas Druid", "count": 1, "from": "command", "token": False}, move, {**move, "seat": "?"}]
    g["plays"][3]["life"] = [{"seat": "Gavin", "life": 37}, {"seat": "?", "life": 1}]
    v.verify(g, all_decks())
    assert [(c["card"], c["from"], c["to"]) for c in g["plays"][0]["changes"]] == [("Misty Rainforest", "hand", "battlefield")]
    assert g["plays"][5]["changes"][0]["to"] == "graveyard"
    assert [(c["seat"], c["card"], c["from"], c["controller"]) for c in g["plays"][3]["changes"]] == [
        ("Jesse", "Harabaz Druid", "command", ""), ("Gavin", "Goblin Token", "none", "")]
    assert g["plays"][3]["life"] == [{"seat": "Gavin", "life": 37}]


def test_cards_from_another_deck_and_dead_players_fail():
    g = game()
    for p in g["plays"][:5]: p["cards"] = ["Black Lotus"]
    g["eliminated"][0]["turn"] = 10
    check, _ = v.verify(g, all_decks())
    assert check["status"] == "needs review"
    assert g["plays"][0]["issues"] == ["Black Lotus is not in this deck"]
    assert g["plays"][34]["issues"] == ["player was already out"]


def test_attacking_with_a_token_is_fine():
    g = game()
    g["plays"][4].update(action="attack", cards=["Myr Token"])
    assert v.verify(g, all_decks())[0]["plays_ok"] == 1.0


def test_unclear_winner_needs_review():
    assert "winner unclear" in v.verify({**game(), "winner": ""}, all_decks())[0]["problems"]


LOOKUP = dk.lookup_cards      # the real one, which offline() replaces
GAME_TALK = "I untap, play a land and attack you with the creature. " * 400


@pytest.fixture
def vids(web, monkeypatch):
    main.db.run("DELETE FROM videos")
    main.db.run("DELETE FROM channels")
    main.videos.counted = dict.fromkeys(v.SERVICES, time.time())
    main.db.run("DELETE FROM settings WHERE key LIKE 'secret:%' OR key LIKE 'llm%' OR key LIKE 'videos%'")
    for f in [*main.videos.matches.iterdir(), *main.videos.review.iterdir(), *main.videos.texts.iterdir(), *main.videos.drafts.iterdir(), *main.videos.halves.iterdir()]: f.unlink()
    monkeypatch.setattr(main.videos, "step", lambda *_: False)      # the tests drive the queue themselves
    for name in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY"): monkeypatch.setenv(name, "")
    monkeypatch.setattr(main.videos, "stack", dict.fromkeys(v.SECRETS, ""))
    monkeypatch.setattr(main.llm, "stack", {**dict.fromkeys(llm.SECRETS, ""), "anthropic_key": "k"})
    monkeypatch.setattr(main.agent, "env", {"ANTHROPIC_API_KEY": "k"})
    monkeypatch.setattr(v, "linked_decks", lambda text: all_decks())
    monkeypatch.setattr(main.videos, "rebuilder", None)      # no Forge, except where a test brings its own
    monkeypatch.setattr(main.videos, "slow", {})
    monkeypatch.setitem(v.DEFAULTS, "rebuilds", 0)       # test_reconstruct.py turns it on
    main.videos.resume()
    return main.videos


def step(vids):
    """One piece of every kind of work, and then the checks of the game that was just read."""
    busy = v.Videos.step(vids)
    return v.Videos.step(vids, "check") or busy


def answer(monkeypatch, game):
    monkeypatch.setattr(main.llm, "ask", lambda *_, **kw: llm.Answer(json.loads(json.dumps(game)), "test"))


def upload(web, **kw):
    return web.post("/api/videos", json={"text": GAME_TALK, "link": "https://youtu.be/abcdefghijk?t=3", "title": "T", **kw})


def only(web):
    return web.get("/api/videos/list").json()[0]


def test_uploaded_game_is_saved_with_tags(web, vids, monkeypatch):
    answer(monkeypatch, game())
    assert upload(web).status_code == 201
    assert "already in the queue" in upload(web).json()["detail"]
    assert step(vids) and only(web)["status"] == "verified"
    saved = json.loads((vids.matches / "abcdefghijk.json").read_text())
    assert saved["id"] == "youtube-abcdefghijk" and saved["tags"]["source"]["url"] == "https://www.youtube.com/watch?v=abcdefghijk"
    assert [(d["bracket"], d["bracket_from"]) for d in saved["tags"]["decks"]][:2] == [(4, "creator"), (2, "estimated minimum")]
    assert len(saved["plays"]) == 36
    assert web.delete("/api/videos/abcdefghijk").status_code == 200
    assert not list(vids.matches.iterdir()) and not web.get("/api/videos/list").json()


def test_other_videos_are_left_out(web, vids, monkeypatch):
    answer(monkeypatch, {"is_commander_game": False, "why": "a deck tech"})
    upload(web)
    step(vids)
    assert only(web)["status"] == "skipped" and "deck tech" in only(web)["note"]
    assert list(vids.texts.iterdir()) and not list(vids.matches.iterdir())      # kept, so it is never paid for again


def test_doubtful_games_wait_for_the_person(web, vids, monkeypatch):
    answer(monkeypatch, {**game(), "winner": ""})
    upload(web)
    step(vids)
    assert only(web)["status"] == "review" and not list(vids.matches.iterdir())
    web.post("/api/videos/abcdefghijk/accept")
    assert only(web)["status"] == "verified" and (vids.matches / "abcdefghijk.json").exists()


def test_word_and_subtitle_files():
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w") as z: z.writestr("word/document.xml", "<w:p><w:t>I play</w:t></w:p><w:p><w:t>Tom &amp; Jerry</w:t></w:p>")
    assert v.read_upload("a.DOCX", f.getvalue()) == "I play\nTom & Jerry"
    assert v.read_upload("a.srt", b"1\n00:00:01,000 --> 00:00:02,000\nHello\n") == "Hello"
    for name, data in (("a.docx", b"no"), ("a.txt", b"\0\1")):
        with pytest.raises(dk.DeckError): v.read_upload(name, data)
    with pytest.raises(dk.DeckError): v.Videos.upload(None, v.Upload(file=base64.b64encode(b"short").decode(), filename="a.txt"))


def test_secrets_are_never_sent_back(web, vids):
    assert "Portainer" in web.put("/api/videos/config", json={"github_token": "s3cret"}).json()["detail"]
    main.db.set_setting("secret:github_token", "s3cret")      # from when the app took keys
    r = web.put("/api/videos/config", json={"limit": 2, "channels": ["@a", " ", "@a"]})
    assert "s3cret" not in r.text and r.json()["secrets"]["github_token"]["saved"] and r.json()["channels"] == ["@a"] and vids.secret("github_token") == "s3cret"
    vids.stack["github_token"] = "stack"
    assert vids.secret("github_token") == "stack"
    assert web.put("/api/videos/config", json={"github_token": ""}).json()["secrets"]["github_token"] == {"variable": "GITHUB_TOKEN", "stack": True, "saved": False}
    assert web.put("/api/videos/config", json={"github_repo": "a/b/../c"}).status_code == 422


class Reply:
    def __init__(self, code, data=None): self.status_code, self.data, self.headers = code, data, {}
    def json(self): return self.data


IDS = ["ccccccccccc", "bbbbbbbbbbb", "aaaaaaaaaaa"]      # newest first, like the services


def item(i, title="Commander game", **kw): return {"title": title, "author": "C", "description": "d", "channel": {"title": "C"}, "lengthText": "1:02:03", **kw, "videoId": i, "id": i}


def service(url, params, pages, spent=()):
    """Answers like the four transcript services do, as their documentation shows."""
    if any(host in url for host in spent): return Reply(402)
    page = int(params.get("continuation") or params.get("continuationToken") or 0)
    more = {"continuation_token": str(page + 1), "continuationToken": str(page + 1), "has_more": True} if page + 1 < len(pages) else {}
    if url.endswith("/me/limits"): return Reply(200, {"data": {"monthlyUsageCycle": {"endAt": "2027-01-10T23:59:59.999Z"}, "limits": {"maxMonthlyUsageUsd": 5},
                                                               "current": {"monthlyUsageUsd": 1.25}}})
    if url.endswith("/credit-balance"): return Reply(200, {"success": True, "creditCount": 88})
    if url.endswith("/runs"): return Reply(201, {"data": {"id": "r", "status": "RUNNING"}})
    if "actor-runs/" in url: return Reply(200, {"data": {"id": "r", "status": "SUCCEEDED", "defaultDatasetId": "d", "defaultKeyValueStoreId": "k"}})
    if url.endswith("RUN_SUMMARY.json") and "refused" in spent: return Reply(200, {"transcripts_delivered": 0, "source_errors": [
        {"code": "SOURCE_UNAVAILABLE", "detail": "Video not playable (ANDROID: LOGIN_REQUIRED)"}]})
    if url.endswith("RUN_SUMMARY.json"): return Reply(200, {"failed": [{"error": "NO_TRANSCRIPT"}]})
    if "api.apify.com" in url: return Reply(200, [] if "nothing" in spent else [{"video_id": IDS[0], "title": "T", "channel": "C", "text": GAME_TALK, "description": "d"}])
    if url.endswith("/me"): return Reply(200, {"plan": "Free", "maxCredits": 100, "usedCredits": 30})
    if url.endswith("/channel/latest"): return Reply(200, {"results": pages[0][:15]})
    if url.endswith("youtube/channel/videos") and "supadata" in url: return Reply(200, {"videoIds": [x["id"] for p in pages for x in p]})
    if url.endswith("/channel/videos"): return Reply(200, {"results": pages[page], **more})
    if url.endswith("/channel-videos"): return Reply(200, {"videos": pages[page], **more})
    if url.endswith("/metadata"): return Reply(200, {"title": "T", "description": "d", "createdAt": "2026-12-01T00:00:00Z", "author": {"displayName": "C"}})
    if url.endswith("/youtube/video"): return Reply(200, {"title": "T", "description": "d", "publishDate": "2026-12-01T00:00:00Z", "channel": {"title": "C"}})
    if url.endswith("/job1"): return Reply(200, {"status": "completed", "content": GAME_TALK})
    if "supadata" in url: return Reply(202, {"jobId": "job1"})
    if url.endswith("/account.json"): return Reply(200, {"searches_per_month": 250, "total_searches_left": 240})
    if "serpapi.com" in url: return Reply(200, {"error": "YouTube Video Transcript hasn't returned any results for this query."} if "nothing" in spent else
                                          {"transcript": [{"start_ms": 61000, "end_ms": 62000, "snippet": GAME_TALK}]})
    if "getcontentapi.com" in url: return Reply(404) if "nothing" in spent else Reply(200, {"data": {"title": "T", "channel": "C", "content": GAME_TALK, "transcript": [{"start": 61.5, "duration": 2, "text": GAME_TALK}]}})
    if "scrapecreators" in url: return Reply(200, {"transcript": [{"text": GAME_TALK, "startTimeText": "0:01"}]})
    return Reply(200, {"transcript": GAME_TALK})


@pytest.fixture
def services(monkeypatch):
    calls, spent, pages = [], [], [[item(i) for i in IDS]]

    def call(url, params=None, **_):
        calls.append((url, params or {}))
        return service(url, params or {}, pages, spent)
    monkeypatch.setattr(v.httpx, "get", call)
    monkeypatch.setattr(v.httpx, "post", call)
    monkeypatch.setattr(v.time, "sleep", lambda s: None)
    return calls, spent, pages


def transcripts(calls):
    return [p.get("video_url") or p.get("url", "")[-11:] for u, p in calls if u.endswith("/transcript")]


def channel(web): return web.get("/api/videos").json()["channels"][0]


@pytest.mark.parametrize("name", v.LISTERS)
def test_a_channel_is_read_from_its_first_game_to_today(web, vids, monkeypatch, services, name):
    calls, _, pages = services
    answer(monkeypatch, game())
    assert "key" in web.post("/api/videos/search").json()["detail"]
    vids.stack[name + "_key"] = "k"
    web.put("/api/videos/config", json={"channels": ["@c"], "limit": 2})
    pages.append([item("ddddddddddd", "Top 10 Commander cards"), item("eeeeeeeeeee", "Commander short", lengthText="9:59"), item("fffffffffff")])
    assert not step(vids) and not calls                                  # off: nothing is spent
    web.post("/api/videos/search")
    while step(vids): pass
    ch = channel(web)
    titled = name != "supadata"
    assert ch["listed"] and ch["videos"] == 6 and ch["to_fetch"] == (4 if titled else 6) and not transcripts(calls) and not web.get("/api/videos").json()["searching"]
    assert [x["id"] for x in web.get("/api/videos/list?channel=@c").json()] == ["fffffffffff", *([] if titled else ["eeeeeeeeeee", "ddddddddddd"]), *reversed(IDS)]
    assert len(web.get("/api/videos/left-out?channel=@c").json()) == (2 if titled else 0)
    web.put("/api/videos/config", json={"daily": True})
    while step(vids): pass
    got = transcripts(calls)
    assert got == ["fffffffffff", *([] if titled else ["eeeeeeeeeee", "ddddddddddd"]), *reversed(IDS)]      # oldest first, and all of them
    ch = channel(web)
    assert ch["to_fetch"] == 0 and ch["passed"] == 2 and ch["to_read"] == len(got) - 2      # the AI keeps to its limit
    web.put("/api/videos/config", json={"limit": 9})
    while step(vids): pass
    assert channel(web)["passed"] == len(got)

    pages[0].insert(0, item("ggggggggggg"))                               # a new video, the next day
    n = len(calls)
    assert not step(vids) and len(calls) == n
    monkeypatch.setattr(vids, "hour", 0)
    main.db.run("UPDATE channels SET checked=1000")
    while step(vids): pass
    assert transcripts(calls) == [*got, "ggggggggggg"] and channel(web)["to_fetch"] == 0
    assert main.db.one("SELECT id FROM videos ORDER BY place DESC LIMIT 1")["id"] == "ggggggggggg"
    assert len({u for u, _ in calls[n:] if u.endswith("/channel/latest")}) == (name == "transcriptapi")      # the free look


def test_listing_goes_on_after_a_pause(web, vids, monkeypatch, services):
    calls, spent, pages = services
    pages.append([item("fffffffffff")])
    pages.append([item("hhhhhhhhhhh")])
    vids.stack["transcriptapi_key"] = "k"
    web.put("/api/videos/config", json={"channels": ["@c"], "daily": True})
    assert step(vids) and channel(web)["videos"] == 3 and not transcripts(calls)      # not before the first game is known
    spent.append("transcriptapi.com")
    assert not step(vids) and "no free credits" in web.get("/api/videos").json()["fetch_blocked"]
    n = len(calls)
    assert not step(vids) and len(calls) == n
    spent.clear()
    vids.resting.clear()                                                  # hours later
    vids.state["fetch_until"] = 0
    calls.clear()
    monkeypatch.setattr(main.llm, "ask", lambda *_, **kw: (_ for _ in ()).throw(llm.Blocked("no plan")))
    while step(vids): pass
    assert [p.get("continuation") for u, p in calls if u.endswith("/channel/videos")] == ["1", "2"]
    assert transcripts(calls) == ["hhhhhhhhhhh", "fffffffffff", *reversed(IDS)]      # fetched although the AI cannot read them
    assert web.get("/api/videos").json()["blocked"] == "no plan" and web.get("/api/videos").json()["fetch_blocked"] is None
    vids.resume()
    calls.clear()
    step(vids)
    assert not transcripts(calls)                                         # paid for once


def test_titles_can_be_sorted_by_hand(web, vids, services):
    calls, _, pages = services
    pages[0] = [item("aaaaaaaaaaa", "Commander game"), item("bbbbbbbbbbb", "My life story")]
    vids.stack["scrapecreators_key"] = "k"
    web.put("/api/videos/config", json={"channels": ["@c"]})
    web.post("/api/videos/search")
    while step(vids): pass
    def status(): return {x["id"][0]: x["status"] for path in ("list", "left-out") for x in web.get(f"/api/videos/{path}?channel=@c").json()}
    assert status() == {"a": "listed", "b": "aside"}
    web.post("/api/videos/aaaaaaaaaaa/leave")
    web.put("/api/videos/config", json={"title_words": ["commander", "story"]})
    assert status() == {"a": "aside", "b": "listed"}                      # the words again, except for what was moved
    assert web.post("/api/videos/aaaaaaaaaaa/pick").status_code == 200 and web.post("/api/videos/aaaaaaaaaaa/x").status_code == 404
    step(vids)
    assert transcripts(calls) == ["aaaaaaaaaaa"]                          # picked by hand: fetched although the channels are off


def test_apify_cannot_list_but_still_fetches(web, vids, monkeypatch, services):
    answer(monkeypatch, game())
    vids.stack["apify_key"] = "k"
    web.put("/api/videos/config", json={"channels": ["@c"], "daily": True})
    upload(web, text="", link="https://youtu.be/ccccccccccc")
    step(vids)
    assert only(web)["status"] == "verified" and main.db.one("SELECT description FROM videos")["description"] == "d"
    assert not step(vids) and "Listing a channel needs a key of TranscriptAPI" in web.get("/api/videos").json()["fetch_blocked"]


def test_the_next_service_takes_over(web, vids, monkeypatch, services):
    calls, spent, _ = services
    answer(monkeypatch, game())
    vids.stack.update(transcriptapi_key="k", scrapecreators_key="k")
    spent.append("transcriptapi.com")
    upload(web, text="")
    assert step(vids) and only(web)["status"] == "verified"
    assert [(s["label"], s["why"]) for s in web.get("/api/videos").json()["services"]] == [("TranscriptAPI", "TranscriptAPI has no free credits left"), ("ScrapeCreators", None)]
    assert sum("transcriptapi.com" in u for u, _ in calls) == 1      # not asked again
    spent.append("scrapecreators.com")
    upload(web, text="", link="https://youtu.be/bbbbbbbbbbb")      # clears the pause: the person may have changed something
    assert not step(vids) and [x["status"] for x in web.get("/api/videos/list").json()] == ["verified", "listed"]
    assert "ScrapeCreators has no free credits left" in web.get("/api/videos").json()["fetch_blocked"]


def test_the_progress_is_shown(web, vids, monkeypatch, services):
    calls, spent, _ = services
    vids.stack.update({k + "_key": "k" for k in v.SERVICES})
    main.db.set_setting("videos_credits", {})
    vids.counted.clear()
    step(vids)
    def left(): return {s["label"]: s["credits"] and s["credits"]["left"] for s in web.get("/api/videos").json()["services"]}
    assert left() == {"ContentAPI": None, "TranscriptAPI": None, "Supadata": 70, "ScrapeCreators": 88, "SerpApi": 240, "Apify": 3.75}
    n = len(calls)
    step(vids)
    assert len(calls) == n                                                # not asked at every step
    spent += ["getcontentapi.com", "serpapi.com", "transcriptapi.com", "supadata", "scrapecreators", "apify"]
    upload(web, text="")
    vids.counted.clear()
    main.db.set_setting("videos_credits", {})
    assert not step(vids) and set(left().values()) == {None}              # a failed count changes nothing else
    view = web.get("/api/videos").json()
    assert all(s["until"] for s in view["services"]) and abs(view["fetch_until"] - time.time() - 6 * 3600) < 60


def test_an_update_in_the_middle_of_a_game_loses_nothing(web, vids, monkeypatch, services):
    calls, _, _ = services
    vids.stack["transcriptapi_key"] = "k"
    upload(web, text="")

    def cut_off(*_, **kw):
        view = web.get("/api/videos").json()
        assert [(w["id"], w["minutes"]) for w in view["work"]] == [("abcdefghijk", 0)]
        raise KeyboardInterrupt
    monkeypatch.setattr(main.llm, "ask", cut_off)
    with pytest.raises(KeyboardInterrupt): step(vids)
    calls.clear()
    fresh = v.Videos(main.db, vids.matches.parent, main.llm)              # the new container
    fresh.stack = vids.stack
    answer(monkeypatch, game())
    assert only(web)["status"] == "waiting" and v.Videos.step(fresh) and v.Videos.step(fresh, "check") and only(web)["status"] == "verified"
    assert not transcripts(calls)
    main.llm.on_change.remove(fresh.resume)


def test_finished_games_go_to_github_once(web, vids, monkeypatch):
    sent = []
    monkeypatch.setattr(v.httpx, "get", lambda *a, **k: Reply(404))
    monkeypatch.setattr(v.httpx, "put", lambda url, json, **k: sent.append((url, json)) or Reply(codes.pop(0)))
    codes = [403, 201]
    answer(monkeypatch, game())
    vids.stack["github_token"] = "t"
    upload(web)
    step(vids)
    step(vids)
    assert "may not write" in web.get("/api/videos").json()["upload_error"] and not only(web)["uploaded"]
    vids.resume()
    step(vids)
    step(vids)
    assert only(web)["uploaded"] and len(sent) == 2
    assert sent[1][0].endswith("/contents/dataset/games/youtube/abcdefghijk.json") and "[skip ci]" in sent[1][1]["message"]
    assert json.loads(base64.b64decode(sent[1][1]["content"]))["winner"] == "Prof"


def test_claude_reads_the_transcript(web, vids, claude, monkeypatch):
    """Through the real Claude Code program, with a stand-in for Anthropic's servers."""
    g = game()
    monkeypatch.setattr(dk, "lookup_cards", lambda names: [info(n, colors="WUBRG") for n in names])
    claude.SCRIPT[:] = [([{"type": "tool_use", "id": "toolu_1", "name": "StructuredOutput", "input": g}], "tool_use"), claude.text("done")]
    upload(web, text="@/etc/hostname " + GAME_TALK)
    assert step(vids) and only(web)["status"] == "verified", only(web)
    asked = claude.REQUESTS[0]
    assert [t["name"] for t in asked["tools"]] == ["StructuredOutput"]
    assert "@/etc/hostname I untap" in json.dumps(asked["messages"])
    claude.SCRIPT[:] = [("rate_limit_error", 429)]
    web.post("/api/videos/abcdefghijk/retry")
    assert not step(vids) and "limit is used up" in web.get("/api/videos").json()["blocked"]


def fix(**kw): return {"corrections": [], "commanders": [], "winner": "", "winner_evidence": "", "eliminated": [], **kw}


def one(action, number, evidence="", *plays): return {"action": action, "number": number, "evidence": evidence, "plays": list(plays)}


def test_corrections_need_proof():
    g, t = game(), corrections.Transcript("[0:01] so I'm going to cast [0:03] Rampent Growth and get an island " + "blah " * 50)
    p = g["plays"][5]
    def used(*c, **kw): return corrections.apply(g, fix(corrections=list(c), **kw), t)[1]
    assert used(one("replace", 6, "I'm going to cast rampant growth and get an island", p)) == 1
    assert used(one("replace", 6, "", p)) == used(one("insert", 6, "Prof attacks everybody with a dragon", p)) == used(one("insert", 99, "I'm going to cast", p)) == 0
    assert used(one("repeated", 6)) == 0 and used(one("doubt", 6)) == 1
    twice = {**g, "plays": [*g["plays"][:6], dict(p), *g["plays"][6:]]}
    assert len(corrections.apply(twice, fix(corrections=[one("repeated", 7), one("repeated", 6)]), t)[0]["plays"]) == 36      # one of the two stays
    assert used(winner="Gavin", winner_evidence="Gavin wins the whole game") == 0 and g == game()


def test_the_stack_wins_over_the_app(web, vids, monkeypatch):
    web.put("/api/videos/config", json={"limit": 2, "min_ok": 50})
    for k, x in {"VIDEO_CHANNELS": "@a, @b\n@a", "VIDEO_LIMIT": "7", "VIDEO_DAILY": "true", "VIDEO_MIN_OK": "900", "GITHUB_UPLOAD": "false", "GITHUB_REPO": ""}.items(): monkeypatch.setenv(k, x)
    given, problems = stack.settings(v.VARIABLES, v.Config, lists=["channels"])
    assert given == {"channels": ["@a", "@b"], "limit": 7, "daily": True, "github_upload": False}
    assert len(problems) == 1 and problems[0].startswith("VIDEO_MIN_OK is not used")
    monkeypatch.setattr(vids, "given", given)
    r = web.put("/api/videos/config", json={"limit": 3, "min_plays": 9}).json()
    assert (r["limit"], r["min_plays"], r["min_ok"]) == (7, 9, 50) and r["stack"]["limit"] == "VIDEO_LIMIT" and "min_ok" not in r["stack"]
    monkeypatch.setattr(vids, "given", {})
    assert vids.config()["limit"] == 2


def test_every_variable_is_in_the_compose_file():
    text = (Path(__file__).parents[2] / "docker-compose.yml").read_text()
    for name in [*v.VARIABLES.values(), *llm.VARIABLES.values()]: assert f"{name}: ${{{name}:-" in text
    for name in [*v.SECRETS.values(), *llm.SECRETS.values(), "APP_PASSWORD"]: assert f"{name}: ${{{name}:-}}" in text      # and holds no key


def test_the_words_know_games_from_talk():
    c = v.DEFAULTS
    good = lambda t: v.promising({"title": t, "seconds": 4000}, c)
    for t in ("One More Mana vs Command Zone | Extra Turns 42 | Magic: The Gathering Commander Gameplay", "We Play w/ BANNED Cards (ft. Crim) | Extra Turns 73 | Commander Gameplay",
              "Rachel Weeks Tries Booster Tutor Commander! Shuffle Up & Play 67", "Commander Cube w/ Brandon Sanderson | Game Knights 31 | EDH Gameplay",
              "Modern Horizons 3 w/ Andrew Dismukes | Game Knights 70 | MTG Commander EDH", "Aetherdrift Commander First Look | Commander at Home Episode 57"):
        assert good(t), t
    for t in ("EDH vs Modern | The Command Zone 47", "Most Wanted Reprints | The Command Zone #84 | EDH", "Game Knights: Roundtable – M21 | 04 | Commander", "Is Infect Too Strong? | The Command Zone | Commander EDH",
              "Don’t Buy Aetherdrift! 5 New Commander Cards", "Splinter Twin vs Birthing Pod In Modern | Shuffle Up & Play #2", "What’s Wrong With Your Commander Deck?"):
        assert not good(t), t


def test_better_words_reach_a_saved_list_once(web, vids):
    vids.db.set_setting("videos_words", None)
    vids.db.set_setting("videos", {"title_skip": ["deck tech", "top 5", "booster", "ban", "My word"]})
    vids.better_words()
    words = vids.config()["title_skip"]
    assert {"command zone #", "booster box", "ban", "My word", "deck tech"} <= set(words) and not {"booster", "podcast"} & set(words)
    vids.db.set_setting("videos", {"title_skip": ["booster"]})
    vids.better_words()
    assert vids.config()["title_skip"] == ["booster"]
    vids.db.set_setting("videos_words", 1)                                # had the first list, not the Spanish words
    vids.db.set_setting("videos", {"title_words": ["edh", "Mine"], "title_skip": ["booster", "LORE"]})
    vids.better_words()
    c = vids.config()
    assert c["title_words"] == ["edh", "Mine", *v.SPANISH] and c["title_skip"][:2] == ["booster", "LORE"] and "abrimos" in c["title_skip"] and "lore" not in c["title_skip"]


def test_spanish_titles():
    good = lambda t: v.promising({"title": t, "seconds": 4000}, v.DEFAULTS)
    for t in ("COMMANDER ep.12 | Mazos de alto nivel", "COMMANDER ep.21 | Comandantes de El señor de los anillos ft. Jacky CooLifeGame", "¿Unos Cartones? ep.2 | Lathril, Edgar Markov, Prosper, Atraxa",
              "La primera partida de IluTV", "COMMANDER ep.35 | Horizontes de Modern III", "Some cardboard boxes? | WITH PATRONS", "Partida de Commander: 4 comandantes nuevos"):
        assert good(t), t
    for t in ("Análisis Commander: Dolor Multicolor | Dominaria Unida", "ANALISIS COMMANDER", "Formatos y variaciones de COMMANDER", "Transformamos el Starter Kit Assassin's Creed en COMMANDER",
              "¿Cómo monto un mazo de COMMANDER?", "¿Unos cartones 1vs1? | MODERN con @aliadeschain", "¿Qué son los niveles de poder en COMMANDER?", "Hoy jugamos: ROOT", "¿Unos cartones? Vol.4 | Oathbreaker: Kaito, Arlinn",
              "Las mejores cartas de Commander", "¡Un preconstruido con 6 comandantes! | Análisis #MTGxTMNT"):
        assert not good(t), t


@pytest.mark.parametrize("name", ["contentapi", "serpapi"])
def test_services_with_timed_lines(services, name):
    _, spent, _ = services
    one = v.SERVICES[name]("k")
    assert one.transcript(IDS[0])["text"].startswith("[1:01] I untap")
    spent.append("nothing")
    assert one.transcript(IDS[0]) is None


def test_a_game_waits_for_a_better_model(web, vids, monkeypatch):
    tries = []

    def ask(_, prompt, *more, **kw):
        tries.append(prompt)
        raise llm.Later("the stand-in failed", time.time() + 999)
    monkeypatch.setattr(main.llm, "ask", ask)
    upload(web)
    upload(web, link="https://youtu.be/bbbbbbbbbbb")
    while step(vids): pass
    assert len(tries) == 2 and [x["status"] for x in web.get("/api/videos/list").json()] == ["waiting"] * 2 and not web.get("/api/videos").json()["blocked"]


def test_new_words_also_spare_the_ai(web, vids):
    vids.add({"id": "talk", "title": "EDH talk"}, "waiting")
    (vids.texts / "talk.txt").write_text("kept")
    vids.configure(v.Config(title_skip=["talk"]))
    assert vids.db.one("SELECT status FROM videos WHERE id='talk'")["status"] == "aside" and (vids.texts / "talk.txt").exists()
    vids.pick("talk", True)
    assert vids.db.one("SELECT status FROM videos WHERE id='talk'")["status"] == "listed"


def test_pause_and_stop(web, vids, monkeypatch, services):
    calls, _, pages = services
    vids.stack["transcriptapi_key"] = "k"
    answer(monkeypatch, game())
    web.put("/api/videos/config", json={"channels": []})
    hold = lambda x: web.put("/api/videos/hold", json={"state": x}).raise_for_status()
    status = lambda: {x["id"]: x["status"] for x in web.get("/api/videos/list").json()}
    vids.db.run("DELETE FROM videos")
    mine = upload(web, link="").json()["id"]
    upload(web, text="", link="https://youtu.be/bbbbbbbbbbb")
    hold("stopped")
    assert not step(vids) and not calls and status() == {mine: "waiting", "bbbbbbbbbbb": "listed"}
    hold("paused")
    step(vids)
    assert not calls and status() == {mine: "verified", "bbbbbbbbbbb": "listed"}      # the AI reads what is there
    assert web.post("/api/videos/search").status_code == 400
    hold("")
    assert web.get("/api/videos").json()["daily"]                         # Start also turns the channels on
    while step(vids): pass
    assert status()["bbbbbbbbbbb"] == "verified" and len(transcripts(calls)) == 1


def test_a_stop_keeps_what_the_ai_has_done(web, vids, monkeypatch):
    asked = []
    def ask(*_, **kw):
        asked.append(1)
        vids.hold("stopped")
        return llm.Answer(game(), "test")
    monkeypatch.setattr(main.llm, "ask", ask)
    upload(web)
    step(vids)
    assert asked == [1] and only(web)["status"] == "waiting" and only(web)["done"] == 2
    vids.hold("")
    step(vids)
    assert asked == [1] and only(web)["status"] == "verified"      # it goes on with the checks, and the AI is not asked again


class Forge:
    """Stands in for the rebuilder. `wrong` is the share of the plays that it can't do, None when it can't say anything."""
    def __init__(self, wrong): self.wrong, self.tries, self.kept = wrong, [], []
    matches = property(lambda self: main.matches)
    def adopt(self, path, tried): self.kept.append((path.stem, tried))

    def trial(self, vid, record):
        self.tries.append(vid)
        n = len(record["plays"])
        plays = [{"index": i, "state": "failed" if i < n * self.wrong else "played", "frame": i, "notes": ["Seat1 was not in the rebuilt game any more."] if i < n * self.wrong else []} for i in range(n)] if self.wrong is not None else []
        return ({"seats": ["Jesse", "Gavin", "Prof"], "listed": [], "report": {"status": "ok", "plays": plays, "remarks": [], "guesses": {}, "corrections": {}}}, "replay", "record") if plays else None


@pytest.mark.parametrize("wrong,passed", [(0, 1), (.08, 1), (.2, 0), (None, 1)])
def test_forge_checks_the_game_without_an_ai(web, vids, monkeypatch, wrong, passed):
    calls, forge = [], Forge(wrong)
    monkeypatch.setattr(vids, "rebuilder", forge)
    monkeypatch.setattr(main.llm, "ask", lambda *a, **kw: calls.append(1) or llm.Answer(game(), "test"))
    upload(web)
    step(vids)
    record = json.loads(((vids.matches if passed else vids.review) / "abcdefghijk.json").read_text())
    assert only(web)["passed"] == passed and len(calls) == len(forge.tries) == 1 and record["check"]["forge"]["checked"] == (wrong is not None)
    assert ("Forge could not check it" in only(web)["note"]) == (wrong is None)                      # which says nothing about the game
    assert ("Forge could not play 8 of 36 plays" in only(web)["note"]) == (not passed)
    assert [i for i, _ in forge.kept] == (["abcdefghijk"] if passed and wrong is not None else [])   # so that Forge doesn't play it twice


@pytest.mark.parametrize("ended,status", [(12, "ok"), (30, "ok"), (30, "timeout")])
def test_a_rebuilt_game_that_ends_early_proves_nothing(web, vids, monkeypatch, ended, status):
    forge = Forge(0)
    (info, *more), = [forge.trial("x", game())]
    info["report"]["status"] = status
    for p in info["report"]["plays"][36 - ended:]: p.update(state="failed", notes=["The rebuilt game ended before it."])
    forge.trial = lambda *_: (info, *more)
    monkeypatch.setattr(vids, "rebuilder", forge)
    answer(monkeypatch, game())
    upload(web)
    step(vids)
    said = json.loads((vids.matches / "abcdefghijk.json").read_text())["check"]["forge"]
    assert only(web)["passed"] == 1 and said["checked"] == (ended == 12) and (ended == 30 or (said["plays"], said["impossible"]) == (24, 0))


def test_what_the_judge_refuses_does_not_need_forge(web, vids, monkeypatch):
    monkeypatch.setattr(vids, "rebuilder", Forge(0))
    answer(monkeypatch, {**game(), "winner": ""})
    upload(web)
    step(vids)
    assert only(web)["status"] == "review" and not vids.rebuilder.tries


GRIMLOCK = {**info("Grimlock, Dinobot Leader // Grimlock, Ferocious King", colors="WRG"), "layout": "transform", "legal": False}


def test_a_commander_from_a_joke_set(web, vids, monkeypatch):
    asked = []

    def search(query, limit=None):
        asked.append(query)
        extras = [GRIMLOCK, {**GRIMLOCK, "name": "Grimlock, Dinobot Leader", "type": "Other"}] if "Grimlock" in query and "include:extras" in query else []
        return extras + [info(n, colors="WUBRG") for n in DECKS if n in query and "extras" not in query]
    monkeypatch.setattr(v.dk, "lookup_cards", LOOKUP)
    monkeypatch.setattr(v.dk, "archidekt_search", search)
    monkeypatch.setattr(v.dk.time, "sleep", lambda s: None)
    assert [c["name"] for c in LOOKUP(["Grimlock, Ferocious King", "Garth One-Eye", "Nonsense"])] == ["Garth One-Eye", GRIMLOCK["name"]] and len(asked) == 2
    g = game()
    g["players"][2]["commander"] = ["Grimlock, Dinobot Leader"]
    g["plays"][5].update(cards=["Grimlock, Dinobot Leader"])
    monkeypatch.setattr(v, "linked_decks", lambda text: all_decks()[:2])
    monkeypatch.setattr(main.videos, "check_again", lambda: None)
    answer(monkeypatch, g)
    upload(web)
    step(vids)
    note, score = only(web)["note"], only(web)["score"]
    assert "commander not found" not in note and "not legal" not in note and score != 2


def test_the_other_side_of_a_card():
    lists = all_decks()
    lists[0]["cards"] += [{**lists[0]["cards"][1], "name": n, "type": t, "layout": x} for n, t, x in (("Bonecrusher Giant // Stomp", "Creature", "adventure"), ("Malakir Rebirth // Malakir Mire", "Instant", "modal_dfc"))]
    g = game()
    g["plays"][0].update(cards=["Malakir Mire"])
    g["plays"][3].update(cards=["Stomp"])
    v.verify(g, lists)
    assert "issues" not in g["plays"][0] and "issues" not in g["plays"][3]
    assert [g["plays"][k]["changes"][0]["to"] for k in (0, 3)] == ["battlefield", "exile"]


def test_better_checks_reach_old_games_without_an_ai(web, vids, monkeypatch):
    answer(monkeypatch, {**game(), "winner": ""})
    upload(web)
    step(vids)
    path = vids.review / "abcdefghijk.json"
    record = json.loads(path.read_text())
    record["check"]["rebuilt"] = {"parts": 3}
    monkeypatch.setattr(main.llm, "ask", lambda *a, **kw: pytest.fail("asked the AI"))

    def again():
        vids.db.set_setting("videos_checks", 0)
        vids.check_again()
        vids.check_again()
        assert only(web)["status"] == "waiting" and v.Videos.step(vids, "check")
    before = only(web)["note"]
    vids.write(path, record)
    (vids.halves / "abcdefghijk.json").write_text('{"at": 0, "models": []}')      # an older version counted this one although no model answered
    vids.count("videos_rebuilt", 2)
    again()
    assert only(web)["status"] == "review" and only(web)["note"] == before and json.loads(path.read_text())["made"] == record["made"]      # still not good
    assert vids.rebuilt_today() == 1 and not list(vids.halves.iterdir())
    vids.write(path, {**record, "winner": "Prof"})
    again()
    now = json.loads((vids.matches / "abcdefghijk.json").read_text())
    assert only(web)["passed"] == 1 and now["made"] == record["made"] and now["check"]["rebuilt"] == {"parts": 3}


@pytest.mark.parametrize("wrong,passed", [(0, 1), (.2, 0)])
def test_a_missing_check_by_forge_is_made_up_for(web, vids, monkeypatch, wrong, passed):
    monkeypatch.setattr(vids, "rebuilder", Forge(None))
    answer(monkeypatch, game())
    upload(web)
    step(vids)
    path = vids.matches / "abcdefghijk.json"
    stamp = path.stat().st_mtime_ns
    info, *_ = Forge(wrong).trial("x", game())
    assert v.UNCHECKED in only(web)["note"]
    monkeypatch.setattr(vids, "settled", {})
    kept = {**info, "error": None, "stamp": stamp}
    monkeypatch.setattr(main.matches, "rebuilt", lambda key: {**kept, "report": {**kept["report"], "status": "timeout"}})
    vids.settle()
    assert v.UNCHECKED in only(web)["note"]                                # Forge saw only a part
    monkeypatch.setattr(main.matches, "rebuilt", lambda key: kept)
    vids.settle()
    vids.settle()
    assert only(web)["passed"] == passed and v.UNCHECKED not in only(web)["note"]
    assert path.stat().st_mtime_ns == stamp if passed else not path.exists() and "Forge could not play 8 of 36" in only(web)["note"]


def queue(vids, letters):
    for n, i in enumerate(letters):
        vids.add({"id": i * 11, "title": "Game " + i}, "waiting", added=n)
        (vids.texts / f"{i * 11}.txt").write_text(GAME_TALK + i)


def side_by_side(vids, kind, n):
    out = []
    threads = [threading.Thread(target=lambda: out.append(v.Videos.step(vids, kind))) for _ in range(n)]
    for t in threads: t.start()
    return threads, out


def test_several_games_are_read_at_once(web, vids, monkeypatch):
    queue(vids, "abcde")
    vids.db.set_setting("videos", {"limit": 3})
    together, seen = threading.Barrier(4), []

    def ask(_, prompt, *more, **kw):
        seen.append(prompt)
        together.wait(5)      # goes on only when three are here at once
        together.wait(5)
        return llm.Answer(game(), "m")
    monkeypatch.setattr(main.llm, "ask", ask)
    threads, _ = side_by_side(vids, "read", 5)
    together.wait(5)
    now = web.get("/api/videos").json()
    assert sorted(w["id"][0] for w in now["work"]) == ["a", "b", "c"] and {w["kind"] for w in now["work"]} == {"read"} and now["read_today"] == 3
    together.wait(5)
    for t in threads: t.join(5)
    assert len(set(seen)) == len(seen) == 3 and web.get("/api/videos").json()["work"] == []      # the other two are over the number for today
    threads, _ = side_by_side(vids, "check", 5)
    for t in threads: t.join(5)
    assert {r["id"][0]: r["status"] for r in vids.db.all("SELECT id, status FROM videos")} == {"a": "verified", "b": "verified", "c": "verified", "d": "waiting", "e": "waiting"}


def test_one_slow_moment_counts_once(web, vids, monkeypatch):
    queue(vids, "abcde")
    together = threading.Barrier(3)

    def ask(*_, **kw):
        together.wait(5)
        raise llm.Slow("gave no answer")
    monkeypatch.setattr(main.llm, "ask", ask)
    threads, out = side_by_side(vids, "read", 3)
    for t in threads: t.join(5)
    assert out == [True] * 3 and not vids.state["blocked"] and vids.read_today() == 0      # three that waited at the same time are one bad moment


def test_another_answer_ends_a_pause(web, vids, monkeypatch):
    queue(vids, "ab")
    first, second = threading.Event(), threading.Event()

    def ask(_, prompt, *more, **kw):
        if GAME_TALK + "a" in prompt:
            first.set()
            second.wait(5)
            return llm.Answer(game(), "m")
        raise llm.Blocked("limit", time.time() + 99)
    monkeypatch.setattr(main.llm, "ask", ask)
    threads, _ = side_by_side(vids, "read", 1)
    first.wait(5)
    assert not v.Videos.step(vids, "read") and vids.state["blocked"] == "limit"
    second.set()
    threads[0].join(5)
    assert not vids.state["blocked"] and vids.next_try is not None


def test_one_game_tries_after_a_limit(web, vids, monkeypatch):
    queue(vids, "abcd")
    asked = []

    def limit(*_, **kw):
        asked.append(1)
        time.sleep(.1)
        e = llm.Blocked("used up", time.time() + 99)
        e.daily, e.renews = True, time.time() + 9999
        raise e
    monkeypatch.setattr(main.llm, "ask", limit)
    v.Videos.step(vids, "read")
    now = web.get("/api/videos").json()
    assert now["blocked"] == "used up" and now["renews"] > now["until"] and not v.Videos.step(vids, "read")
    for _ in range(2):
        vids.state["until"] = 0                                            # the time is over
        threads, out = side_by_side(vids, "read", 4)
        for t in threads: t.join(5)
        assert out == [False] * 4 and vids.state["until"] > time.time()
    assert len(asked) == 3 and vids.read_today() == 0                      # one game each time, and none of them counts
    vids.state["until"] = 0
    answer(monkeypatch, game())
    assert v.Videos.step(vids, "read") and vids.state["blocked"] is None and vids.state["renews"] is None
    threads, out = side_by_side(vids, "read", 3)
    for t in threads: t.join(5)
    assert out == [True] * 3 and vids.read_today() == 4


def test_a_broken_answer_waits_longer_each_time(web, vids, monkeypatch):
    queue(vids, "a")
    monkeypatch.setattr(main.llm, "ask", lambda *_, **kw: (_ for _ in ()).throw(llm.Broken("lost")))
    waits = []
    for _ in range(3):
        vids.later.clear()
        assert v.Videos.step(vids, "read")
        waits.append(round((vids.later["a" * 11] - time.time()) / 600))
    assert waits == [1, 3, 9] and vids.db.one("SELECT status FROM videos")["status"] == "waiting" and not vids.state["blocked"] and vids.read_today() == 0


def test_one_ai_alone_does_not_drop_a_likely_game(web, vids, monkeypatch):
    queue(vids, "ab")
    asked = []
    monkeypatch.setattr(main.llm, "ask", lambda _, prompt, *a, **kw: asked.append(GAME_TALK + "a" in prompt) or llm.Answer({**game(), "is_commander_game": False, "why": "a deck tech"}, "weak"))
    row = lambda i: vids.db.one("SELECT * FROM videos WHERE id=?", i * 11)  # noqa: E731
    assert v.Videos.step(vids, "read") and row("a")["status"] == "waiting" and "read by weak" in row("a")["note"] and vids.read_today() == 1
    assert v.Videos.step(vids, "read") and not v.Videos.step(vids, "read") and asked == [True, False]      # not before the quota renews
    vids.db.run("UPDATE videos SET refuted=1")
    queue(vids, "c")
    vids.db.run("UPDATE videos SET added=9 WHERE id=?", "c" * 11)
    asked.clear()
    for _ in range(2): v.Videos.step(vids, "read")
    assert asked == [False, True] and row("a")["status"] == "skipped" and row("c")["status"] == "waiting"      # after the others, and then it is final


def test_what_broke_off_is_taken_back(web, vids):
    queue(vids, "abcd")
    for i, status, note in (("a", "failed", "The LLM gateway stopped with an error: Network connection lost."), ("b", "failed", "This is too long for the model"),
                            ("c", "skipped", "Not a Commander game: a deck tech"), ("d", "review", "only 9 plays; reading it again in parts did not help: The connection to X broke off: y")):
        vids.db.run("UPDATE videos SET status=?, note=?, again='done' WHERE id=?", status, note, i * 11)
    vids.db.set_setting("videos_taken_back", None)
    vids.take_back()
    vids.take_back()
    rows = {r["id"][0]: r for r in vids.db.all("SELECT * FROM videos")}
    assert {i: r["status"] for i, r in rows.items()} == {"a": "waiting", "b": "failed", "c": "waiting", "d": "review"}
    assert rows["c"]["refuted"] > time.time() and rows["d"]["again"] is None and rows["a"]["refuted"] is None


def test_only_so_many_threads_work(web, vids, monkeypatch):
    ran = []
    monkeypatch.setattr(vids, "step", lambda kind: ran.append(threading.current_thread().name))
    monkeypatch.setattr(vids, "closing", False)
    vids.db.set_setting("videos", {"parallel": 2})
    threads = [threading.Thread(target=vids._loop, args=(f"read {i}",), name=f"read {i}") for i in range(1, 5)]
    for t in threads: t.start()
    time.sleep(.3)
    vids.closing = True
    vids.nudge()
    for t in threads: t.join(5)
    assert set(ran) == {"read 1", "read 2"}


def test_an_update_waits_for_the_transcript(vids, monkeypatch):
    done = []
    monkeypatch.setattr(vids, "step", lambda kind: kind == "fetch" and (time.sleep(.3), done.append(1)) and True)
    monkeypatch.setattr(vids, "threads", {})
    monkeypatch.setattr(vids, "closing", False)
    v.Videos.start(vids)
    time.sleep(.1)
    vids.close()
    assert done and not vids.threads["fetch"].is_alive()


def test_each_video_says_how_far_it_is(web, vids, monkeypatch):
    row = lambda: web.get("/api/videos/list").json()[0]
    answer(monkeypatch, game())
    upload(web)
    assert (row()["done"], row()["passed"]) == (1, None)
    step(vids)
    assert (row()["done"], row()["passed"], row()["score"]) == (3, 1, 0)
    main.db.run("INSERT INTO judgements(match_id,stamp,score,model,created,review) VALUES('video:abcdefghijk','x',2,'x',0,'{}')")
    assert row()["passed"] == 0                                           # a big error
    web.post("/api/videos/abcdefghijk/retry")
    answer(monkeypatch, {**game(), "winner": ""})
    step(vids)
    assert row()["status"] == "review" and row()["passed"] == 0 and "winner unclear" in row()["note"]
    web.post("/api/videos/abcdefghijk/accept")
    assert row()["passed"] == 1 and row()["note"].startswith("Accepted by you: ")


def test_one_service_alone_cannot_say_there_is_no_transcript(web, vids, monkeypatch, services):
    calls, spent, pages = services
    pages[0] = [item(f"{c * 11}") for c in "abcdefgh"]
    vids.stack.update(transcriptapi_key="k", apify_key="k")
    web.put("/api/videos/config", json={"channels": ["@c"], "limit": 1})
    web.post("/api/videos/search")
    while step(vids): pass
    web.put("/api/videos/config", json={"daily": True})
    answer(monkeypatch, game())
    spent += ["transcriptapi.com", "nothing"]
    while step(vids): pass
    ch = channel(web)
    assert ch["to_fetch"] == 8 and ch["skipped"] == 0                     # Apify rests after three, and the rest is not even asked for
    assert sum(u.endswith("/runs") for u, _ in calls) == 3 and "several videos in a row" in web.get("/api/videos").json()["fetch_blocked"]
    spent.clear()
    vids.resume()
    while step(vids): pass
    assert channel(web)["to_fetch"] == 0 and channel(web)["skipped"] == 0


def test_a_hanging_request_is_given_up():
    with pytest.raises(v.Spent) as e: v.within(.05, lambda: time.sleep(1))
    assert e.value.wait == v.SHORT and v.within(1, lambda: 5) == 5


def test_a_short_problem_is_a_short_rest(vids):
    vids.rest("apify", "x", 600)
    first = vids.resting["apify"][0] - time.time()
    vids.rest("apify", "x", 600)
    assert first < 601 and 1190 < vids.resting["apify"][0] - time.time() < 1201


def test_spanish_games_and_sure_series_are_recognized():
    assert v.looks_like_game("Robo carta, enderezo, juego una tierra y ataco con la criatura. " * 300)
    assert not v.looks_like_game("Hoy hablamos de mi viaje a la playa con toda la familia. " * 300)
    assert v.looks_like_game("Well, hello there my friends. " * 600, "COMMANDER ep.4 | Los mazos")


def test_an_unfinished_decklist_proves_little(monkeypatch):
    monkeypatch.setattr(v.dk, "lookup_cards", lambda names: [info(n, colors="W" if n == "Plains" else "WUBRG") for n in names if n != "Nonsense"])
    lists = all_decks()
    for c in lists[0]["cards"]: c["qty"] = 1
    g = game()
    g["plays"][0]["cards"] = ["Plains"]
    g["plays"][3]["cards"] = ["Nonsense"]
    v.verify(g, lists)
    assert "issues" not in g["plays"][0] and g["plays"][3]["issues"] == ["Nonsense is not a card"]
    lists[0]["cards"][1]["qty"] = 99
    v.verify(g, lists)
    assert g["plays"][0]["issues"] == ["Plains is not in this deck"]


def test_a_game_with_many_empty_turns_does_not_pass():
    g = game()
    g["plays"] = [p for p in g["plays"] if p["turn"] not in range(10, 17)]
    check, _ = v.verify(g, all_decks(), min_plays=5)
    assert check["problems"] == ["7 of 36 turns have no play"]


def test_what_went_wrong_gets_a_second_chance_once(web, vids, monkeypatch):
    answer(monkeypatch, game())
    upload(web)
    step(vids)
    passed = json.loads((vids.matches / "abcdefghijk.json").read_text())
    for i, note in (("aaaaaaaaaaa", "No transcript"), ("bbbbbbbbbbb", "Not a Commander game"), ("ccccccccccc", "Not a Commander game: 1v1")):
        vids.add({"id": i, "title": "COMMANDER ep. 3"}, "skipped", note=note)
        if i[0] != "a": (vids.texts / f"{i}.txt").write_text(GAME_TALK)
    vids.db.set_setting("videos_again", None)
    vids.second_chance()
    vids.second_chance()
    assert vids.db.one("SELECT status FROM videos WHERE id='abcdefghijk'")["status"] == "waiting"
    assert {r["id"][:2]: r["status"] for r in vids.db.all("SELECT id, status FROM videos")} == {"ab": "waiting", "aa": "listed", "bb": "waiting", "cc": "skipped"}
    vids.db.run("DELETE FROM videos WHERE id!='abcdefghijk'")
    monkeypatch.setattr(main.llm, "ask", lambda *a, **kw: pytest.fail("checked again without the AI"))
    step(vids)
    again = json.loads((vids.matches / "abcdefghijk.json").read_text())
    assert again["plays"] == passed["plays"] and again["made"] == passed["made"]


def test_sure_games_are_read_first(web, vids, monkeypatch):
    seen = []
    monkeypatch.setattr(main.llm, "ask", lambda _, prompt, *m, **kw: seen.append("Shuffle Up" in prompt) or llm.Answer({**game(), "is_commander_game": False}, "t"))
    for n, (i, t) in enumerate((("aaaaaaaaaaa", "EDH talk"), ("bbbbbbbbbbb", "Shuffle Up & Play 9"))):
        vids.add({"id": i, "title": t}, "waiting", added=n)
        (vids.texts / f"{i}.txt").write_text(GAME_TALK)
    step(vids)
    step(vids)
    assert seen == [True, False]


def test_a_transcript_can_be_read(web, vids):
    upload(web)
    assert web.get("/api/videos/abcdefghijk/transcript").json()["text"] == GAME_TALK.strip()
    assert web.get("/api/videos/bbbbbbbbbbb/transcript").status_code == 404


def test_a_refusal_by_youtube_is_not_a_missing_transcript(web, vids, services):
    calls, spent, _ = services
    spent += ["nothing", "refused"]
    vids.stack["apify_key"] = "k"
    for i in IDS[:2]: upload(web, text="", link="https://youtu.be/" + i)
    for _ in range(5):                                                    # hours apart
        step(vids)
        assert not vids.empty_handed and {x["status"] for x in web.get("/api/videos/list").json()} == {"listed"}
        said = web.get("/api/videos").json()["services"][0]["why"]
        vids.resting.clear()
        vids.state["fetch_until"] = 0
    assert said == "Apify was refused by YouTube: Video not playable (ANDROID: LOGIN_REQUIRED)" and vids.refused == set(IDS[:2])
    assert not main.db.one("SELECT 1 FROM videos WHERE COALESCE(empty,'')!=''")
