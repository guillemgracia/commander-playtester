import json
import sys
import time
from pathlib import Path

import pytest

from app import library as lb
from tests.test_app import add, dk, info, main, wait, web  # noqa: F401  (web is a fixture)
from tests.test_matches import VIDEO

sys.path.insert(0, str(Path(__file__).parents[2] / "dataset"))
import load_matches  # noqa: E402


@pytest.fixture
def lib(web, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(dk, "lookup_cards", lambda names: [{**info(n), "type_line": "Artifact", "text": "Some text"} for n in names])
    return lb.Library(main.db, main.matches, main.engine, tmp_path / "matches.db")


def play(web, name, games=2, **kw):  # noqa: F811
    ids = [add(web, f"{name} {i}") for i in range(4)]
    web.put(f"/api/decks/{ids[0]}/bracket", json={"bracket": 4})
    run = web.post("/api/runs", json={"deck_id": ids[0], "games": games, "opponents": ids[1:], "ai": "mc", "opponent_ai": "heuristic", **kw}).json()
    return wait(web, run["id"])


def playtest(run):
    return f"{run['id']}-{run['seed']}"


def rows_of(lib, run):
    return lib.all("SELECT * FROM matches WHERE playtest=? AND id LIKE 'forge:%' ORDER BY id", playtest(run))


def test_playtests_arrive_whole_and_stay(web, lib):  # noqa: F811
    run = play(web, "Whole", 3)
    lib.sync()
    assert lib.error is None
    rows = rows_of(lib, run)
    assert len(rows) == 3 and all(r["engine"] == "fake" and r["engine_revision"] == "abc123" for r in rows)
    for r, g in zip(rows, run["game_list"]):
        seats = lib.all("SELECT * FROM seats WHERE match_id=? ORDER BY seat", r["id"])
        assert r["winner"] == g["result"]["winner"] and [s["name"] for s in seats] == [s["name"] for s in g["seats"]]
        mine = seats[g["hero"]]
        assert (mine["tested"], mine["player"], mine["bracket"], mine["bracket_from"]) == (1, "mc", 4, "person")
        assert r["first_seat"] == 2
        assert sum(s["won"] or 0 for s in seats) == (r["winner"] is not None and r["finished"])
        assert lib.one("SELECT steps, real_steps, kind FROM records WHERE match_id=?", r["id"]) == {"steps": 4, "real_steps": 4, "kind": "choices"}
        assert lib.one("SELECT SUM(qty) n FROM deck_cards WHERE hash=?", mine["deck"])["n"] == 100
    assert lib.one("SELECT text FROM cards WHERE name='Sol Ring'")["text"]
    before = lib.all("SELECT * FROM matches ORDER BY id")
    lib.sync()
    assert lib.all("SELECT * FROM matches ORDER BY id") == before          # nothing twice, nothing rewritten
    web.delete(f"/api/runs/{run['id']}")
    lib.sync()
    assert len(rows_of(lib, run)) == 3


def test_older_records_find_their_game(web, lib):  # noqa: F811
    """Results from before an engine named its record, and a record whose playtest was deleted."""
    run, gone = play(web, "Older", 4), play(web, "Gone", 1)
    keys = {}
    for g in run["game_list"]:
        result = g["result"]
        keys[g["id"]] = result.pop("record")
        main.db.run("UPDATE games SET result=? WHERE id=?", json.dumps(result), g["id"])
    web.delete(f"/api/runs/{gone['id']}")
    lib.sync()
    assert {int(r["app_id"][6:]): r["record_key"] for r in rows_of(lib, run)} == keys
    stray = lib.one("SELECT * FROM matches WHERE id=?", "forge-record:" + gone["game_list"][0]["result"]["record"])
    seats = lib.all("SELECT * FROM seats WHERE match_id=?", stray["id"])
    assert stray["playtest"] is None and {s["bracket"] for s in seats} == {None} and seats[0]["record_name"] == "Seat1"


def test_look_ahead_from_before_the_fix_is_in_doubt(web, lib, tmp_path):  # noqa: F811
    fixed, old, late = play(web, "Fixed", 1), play(web, "Broken", 1), play(web, "Broken too", 1)

    def forget(run):
        [g] = run["game_list"]
        main.db.run("UPDATE games SET result=? WHERE id=?", json.dumps({k: v for k, v in g["result"].items() if k != "engine_revision"}), g["id"])

    def doubts():
        return {run["id"]: {s["player"]: s["player_doubt"] for s in lib.all("SELECT * FROM seats WHERE match_id=?", rows_of(lib, run)[0]["id"])}
                for run in (fixed, old, late) if rows_of(lib, run)}
    forget(old)
    lib.sync()
    main.db.run("UPDATE games SET status='sent' WHERE run_id=?", late["id"])
    lib.con.execute("DELETE FROM matches WHERE playtest=?", (playtest(late),))
    match_id = rows_of(lib, old)[0]["id"]
    lib.con.execute("INSERT INTO reviews VALUES(?,1,5)", (match_id,))
    lib.con.execute("INSERT INTO notes(match_id,kind,text,better,moment,created,changed) VALUES(?,'bad','Why?','','{}',5,5)", (match_id,))
    # the file as version 1 left it
    lib.con.executescript("DROP VIEW training; ALTER TABLE seats DROP COLUMN player_doubt; CREATE VIEW training AS SELECT * FROM matches; PRAGMA user_version=1;")
    kept = {t: lib.all(f"SELECT * FROM {t} ORDER BY 1, 2") for t in ("matches", "seats", "records", "reviews", "notes")}
    lib.con.close()
    with pytest.raises(ValueError):
        load_matches.Library(lib.path)
    lib = lb.Library(main.db, main.matches, main.engine, lib.path)
    assert kept == {t: [{k: v for k, v in r.items() if k != "player_doubt"} for r in lib.all(f"SELECT * FROM {t} ORDER BY 1, 2")] for t in kept}
    forget(late)                    # an old game that arrives after the upgrade
    main.db.run("UPDATE games SET status='done' WHERE run_id=?", late["id"])
    lib.sync()
    broken = {"mc": lb.LOOK_AHEAD_BROKE, "heuristic": None}
    assert doubts() == {fixed["id"]: {"mc": None, "heuristic": None}, old["id"]: broken, late["id"]: broken}
    assert lib.view()["doubtful"] == lib.one("SELECT COUNT(*) n FROM matches m WHERE EXISTS(SELECT 1 FROM seats WHERE match_id=m.id AND player_doubt<>'')")["n"]
    assert lib.one("SELECT doubtful_players n FROM training WHERE id=?", match_id)["n"] == 1
    with load_matches.Library(lib.path) as data:
        found = {m.id: m for m in data.matches(source="forge", cut_off=True)}
        assert [c["player_doubt"] for c in found[match_id].choices(player="mc")] == [lb.LOOK_AHEAD_BROKE]
        assert not list(found[match_id].choices(player="mc", sure_player=True)) and list(found[match_id].choices(sure_player=True))
        assert list(found[rows_of(lib, fixed)[0]["id"]].choices(player="mc", sure_player=True))


def test_record_that_is_late(web, lib, monkeypatch):  # noqa: F811
    run = play(web, "Late", 1)
    with monkeypatch.context() as m:
        m.setattr(main.engine, "record", lambda key: (_ for _ in ()).throw(lb.httpx.ConnectError("away")))
        lib.sync()
    [row] = rows_of(lib, run)
    assert not lib.one("SELECT 1 FROM records WHERE match_id=?", row["id"])
    lib.sync()
    assert lib.one("SELECT 1 FROM records WHERE match_id=?", row["id"]) and lib.error is None


def test_judge_scores(web, lib):  # noqa: F811
    main.db.con.execute("CREATE TABLE IF NOT EXISTS judgements(match_id TEXT PRIMARY KEY, stamp TEXT NOT NULL, score INTEGER NOT NULL,"
                        " model TEXT NOT NULL, created REAL NOT NULL, review TEXT NOT NULL)")
    run = play(web, "Judged", 3)
    games = [g["id"] for g in run["game_list"]]

    def judged(match_id, score, created):
        main.db.run("INSERT OR REPLACE INTO judgements(match_id,stamp,score,model,created,review) VALUES(?,?,?,?,?,?)", match_id, "x", score, "m", created, "{}")
    judged(f"forge:{games[0]}", 2, time.time())
    judged(f"forge:{games[1]}", 1, 5)               # about an older game that had the same id
    judged("mage:mage-bench-game_20260210_074307", 0, 5)
    lib.sync()
    got = {r["match_id"].split("-")[0]: r["score"] for r in lib.all("SELECT * FROM judgements")}
    assert got.get(f"forge:{games[0]}") == 2 and f"forge:{games[1]}" not in got and got["mage:mage"] == 0
    training = {r["app_id"] for r in lib.all("SELECT app_id FROM training")}
    assert f"forge:{games[0]}" not in training
    judged(f"forge:{games[0]}", 0, time.time())
    lib.sync()
    assert lib.one("SELECT score FROM judgements WHERE match_id LIKE ?", f"forge:{games[0]}-%")["score"] == 0
    main.db.run("DELETE FROM judgements")


def test_videos_follow_their_file(web, lib):  # noqa: F811
    folder = main.matches.videos
    folder.mkdir(exist_ok=True)
    path = folder / "lib1.json"
    path.write_text(json.dumps(VIDEO))
    (folder / "broken.json").write_text("{}")
    lib.sync()
    m = lib.one("SELECT * FROM matches WHERE id='video:lib1'")
    assert m["winner"] == 0 and m["first_seat"] == 0 and json.loads(m["unknown"]) == ["hand", "library", "options"]
    assert [(s["player"], s["bracket"], s["won"]) for s in lib.all("SELECT * FROM seats WHERE match_id='video:lib1' ORDER BY seat")] == [("human", 3, 1), ("human", None, 0)]
    path.write_text(json.dumps({**VIDEO, "winner": "Bo"}))
    lib.sync()
    assert lib.one("SELECT winner, added FROM matches WHERE id='video:lib1'") == {"winner": 1, "added": m["added"]}
    path.unlink()
    (folder / "broken.json").unlink()
    lib.sync()
    assert not lib.one("SELECT 1 FROM matches WHERE source='video'")


def test_download_and_reader(web, lib, tmp_path):  # noqa: F811
    run = play(web, "Reader", 2, seed=5)
    again = play(web, "Reader", 2, seed=5)          # the same games once more
    main.library.sync()
    r = web.get("/api/library").json()
    assert r["error"] is None and next(s for s in r["sources"] if s["source"] == "mage")["recorded"] == 43
    file = tmp_path / "copy.db"
    file.write_bytes(web.get("/api/library/matches.db").content)
    assert not list(Path(main.library.path).parent.glob("tmp*.db"))
    with load_matches.Library(file) as data:
        everything = list(data.matches(cut_off=True))
        ids = {m.info["app_id"] for m in everything}
        assert not ids & {f"forge:{g['id']}" for g in again["game_list"]} and ids & {f"forge:{g['id']}" for g in run["game_list"]}
        parts = [{m.id for m in data.matches(split=s, cut_off=True)} for s in ("train", "validation", "test")]
        assert sum(map(len, parts)) == len(everything) and not parts[0] & parts[1]
        mine = next(m for m in everything if m.info["playtest"] == playtest(run))
        [c] = mine.choices(player="mc")
        assert c["bracket"] == 4 and c["won"] in (0, 1, None) and mine.seats[c["seat_index"]]["tested"]
        assert sum(x["qty"] for x in data.deck(mine.seats[0]["deck"])) == 100
        assert data.card("Sol Ring")["type_line"]
        llm = list(data.matches(source="mage"))
        assert len(llm) == 40 and next(llm[0].choices(real=True))["state"]
        held = list(data.matches(commander="Meren of Clan Nel Toth"))
        rest = list(data.matches(without_commander=["Meren of Clan Nel Toth"]))
        assert held and rest and len(held) + len(rest) == len(list(data.matches()))
        assert not list(data.matches(judged=True)) and not list(data.matches(engine_revision="other"))
