import json
import os
import tempfile
import threading
import time

import pytest

from tests import fake_engine

server = fake_engine.serve(0)
threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ.update(DB_PATH=tempfile.mkdtemp() + "/t.db", ENGINE_URL=f"http://127.0.0.1:{server.server_port}")

from fastapi.testclient import TestClient  # noqa: E402

from app import decks as dk, main  # noqa: E402
from app.stats import summarize, wilson  # noqa: E402

LIST = "Commander\n1 Hylda of the Icy Crown\n\nDeck\n1x Sol Ring (C21) 263\n98 Island\n"


@pytest.fixture(scope="module")
def web():
    with TestClient(main.app) as c:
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
    main.db.set_setting("username", "me")
    pages = {"list": [{"id": 1, "updatedAt": "a", "deckFormat": 3, "owner": {"username": "Me"}},
                      {"id": 2, "updatedAt": "a", "deckFormat": 3, "owner": {"username": "stranger"}},
                      {"id": 3, "updatedAt": "a", "deckFormat": 1, "owner": {"username": "me"}}]}

    def fake(url, what, params=None):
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
    assert all(g["seats"][g["hero"]] == {"name": "Deck 0", "ai": "heuristic"} for g in r["game_list"])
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
