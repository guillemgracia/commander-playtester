import json

import pytest

from app import rebuild as rb
from tests import fake_engine
from tests.test_app import dk, info, main, web  # noqa: F401  (web is a fixture)
from tests.test_matches import VIDEO

TYPES = {"Forest": "Basic Land - Forest", "Boss": "Legendary Creature - Bear", "Chief": "Legendary Creature - Orc", "Zap": "Instant"}


def know(name):
    return info(name, type_line=TYPES[name], type=TYPES[name]) if name in TYPES else None


@pytest.fixture
def game(web, monkeypatch):  # noqa: F811
    """A video game in the app, and nothing else to rebuild."""
    monkeypatch.setattr(dk, "lookup_cards", lambda names: [info(n) for n in names if n != "Nobody Knows"])
    folder = main.matches.videos
    folder.mkdir(exist_ok=True)
    for p in folder.glob("*.json"):
        p.unlink()
    path = folder / "abc.json"
    path.write_text(json.dumps(VIDEO))
    yield path
    path.unlink(missing_ok=True)
    main.rebuilder.sweep()


def test_plan():
    plan = rb.plan(json.loads(json.dumps(VIDEO)), {}, know)
    assert [s["name"] for s in plan["seats"]] == ["Ana", "Bo"] and plan["winner"] == 0
    assert [(t["seat"], [p["index"] for p in t["plays"]]) for t in plan["turns"]] == [(0, [0, 1]), (-1, [2])]      # an instant says nothing about whose turn it is
    assert "[Commander]\n1 Boss" in plan["seats"][0]["dck"] and "1 Zap" in plan["seats"][1]["dck"]
    # a linked decklist wins over the cards that were seen
    cards = [{"name": "Boss", "qty": 1, "commander": True}, {"name": "Forest", "qty": 99, "commander": False}]
    listed = rb.plan(json.loads(json.dumps(VIDEO)), {"Ana": cards}, know)["seats"]
    assert "99 Forest" in listed[0]["dck"] and [s["listed"] for s in listed] == [True, False]


def test_rebuilds_and_shows_it(web, game):  # noqa: F811
    assert web.get("/api/matches/video:abc").json()["rebuild"] is None
    main.rebuilder.sweep()
    m = web.get("/api/matches/video:abc").json()
    assert m["replay"]["seats"][:2] == ["Ana", "Bo"] and m["replay"]["winner"] == 0 and m["replay"]["unknown"] == ["hand", "library"]
    assert [f.get("play") for f in m["replay"]["frames"]] == [None, 0, 1, 2]
    b = m["rebuild"]
    assert (b["plays"], b["fits"], b["failed"]) == (3, 0, 0) and b["remarks"][0].startswith("Bo is out") and b["unlisted"] == ["Ana", "Bo"]
    assert b["notes"][2] == {"play": 2, "turn": 2, "text": "Bo zaps Boss.", "failed": False, "notes": ["Ana had no mana for it."]}
    told = web.get("/api/matches/video:abc?told=true").json()
    assert told["rebuild"] == {"told": True} and told["replay"]["frames"][-1]["text"] != m["replay"]["frames"][-1]["text"]
    assert main.matches.rebuilt_path("abc", "record").exists() and not any(g.startswith("video-") for g in fake_engine.GAMES)


def test_once_until_it_changes(web, game, monkeypatch):  # noqa: F811
    done, real = [], main.rebuilder.rebuild
    monkeypatch.setattr(main.rebuilder, "rebuild", lambda p, health: (done.append(p.stem), real(p, health)))
    main.rebuilder.sweep()
    main.rebuilder.sweep()
    assert done == ["abc"]
    monkeypatch.setattr(rb, "VERSION", rb.VERSION + 1)
    monkeypatch.setattr(main.matches, "noted", lambda match_id: match_id == "video:abc")
    main.rebuilder.sweep()          # notes on its steps keep it as it is
    assert done == ["abc"]
    game.write_text(json.dumps({**VIDEO, "winner": "Bo"}))
    m = web.get("/api/matches/video:abc").json()        # until Forge has played the new list, the list itself is shown
    assert m["rebuild"] is None and m["replay"]["winner"] == 1
    main.rebuilder.sweep()
    assert done == ["abc", "abc"] and web.get("/api/matches/video:abc").json()["rebuild"]["told"] is False
    game.unlink()
    main.rebuilder.sweep()
    assert not list(main.matches.rebuilds.glob("abc*"))


def test_problems_are_kept_and_not_repeated(web, game, monkeypatch):  # noqa: F811
    monkeypatch.setattr(main.engine, "health", lambda: {"ok": True})        # an engine from before rebuilds
    main.rebuilder.sweep()
    assert main.matches.rebuilt("abc") is None
    monkeypatch.undo()
    monkeypatch.setattr(main.engine, "rebuild", lambda *a: "The engine refused the game: no")
    main.rebuilder.sweep()
    assert main.matches.rebuilt("abc")["error"].endswith("no") and main.rebuilder.done(game, main.engine.health())
    assert web.get("/api/matches/video:abc").json()["rebuild"] is None


def test_failed_games_get_another_try(web, game, monkeypatch):  # noqa: F811
    health, tries = {"rebuilds": 1, "revision": "old"}, []
    monkeypatch.setattr(main.engine, "health", lambda: health)
    monkeypatch.setattr(main.rebuilder, "wait", lambda gid, limit=None: tries.append(gid) or {"error": "Forge broke", "result": None})
    monkeypatch.setattr(main.engine, "log", lambda gid: "Forge broke\n at Guide.put")
    main.rebuilder.sweep()
    main.rebuilder.sweep()
    assert len(tries) == 1 and main.matches.rebuilt("abc")["log"].endswith("Guide.put")
    monkeypatch.undo()
    monkeypatch.setattr(main.engine, "health", lambda: health)
    health["revision"] = "new"
    main.rebuilder.sweep()
    assert main.matches.rebuilt("abc")["error"] is None and "log" not in main.matches.rebuilt("abc")
    # one that worked is only played again when the engine says it rebuilds better now
    stamp = main.matches.rebuilds.joinpath("abc.json").stat().st_mtime_ns
    health["revision"] = "newer"
    main.rebuilder.sweep()
    assert main.matches.rebuilds.joinpath("abc.json").stat().st_mtime_ns == stamp
    health["rebuilds"] = 2
    monkeypatch.setattr(main.matches, "noted", lambda match_id: True)
    main.rebuilder.sweep()
    assert main.matches.rebuilt("abc")["engine"] == 1
    monkeypatch.setattr(main.matches, "noted", lambda match_id: False)
    main.rebuilder.sweep()
    assert main.matches.rebuilt("abc")["engine"] == 2


def test_a_trial_is_not_played_again(web, game, monkeypatch):  # noqa: F811
    tried = main.rebuilder.trial("abc", json.loads(json.dumps(VIDEO)))
    main.rebuilder.adopt(game, tried)
    monkeypatch.setattr(main.rebuilder, "rebuild", lambda *a: pytest.fail("Forge played it twice"))
    main.rebuilder.sweep()
    assert web.get("/api/matches/video:abc").json()["rebuild"]["plays"] == 3
