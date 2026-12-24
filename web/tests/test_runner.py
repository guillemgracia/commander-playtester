"""Preparing a playtest when something goes wrong half way. Each test has its own database."""
import json
import threading
import time

import httpx
import pytest

from app import decks as dk
from app.db import DB
from app.runner import Runner


class Engine:
    def health(self):
        return {"workers": 1}

    def check(self, dck, timeout=60):
        return [], []


@pytest.fixture
def runner(tmp_path):
    return Runner(DB(str(tmp_path / "t.db")), Engine())


def new_run(db, games=20):
    decks = [dk.parse_text(f"Commander\n1 Boss {i}\n\nDeck\n99 Island", f"Deck {i}") for i in range(4)]
    ids = [db.save_deck(d, "mine") for d in decks]
    return db.run("INSERT INTO runs(deck_id,snapshot,created,games,ai,opponent_ai,opponents,seed,status) VALUES(?,?,1,?,'mc','mc',?,7,'preparing')",
                  ids[0], decks[0]["hash"], games, json.dumps({"mode": "decks", "deck_ids": ids[1:], "bracket": None}))


def games(db, run_id):
    return db.one("SELECT COUNT(*) n FROM games WHERE run_id=?", run_id)["n"]


def test_a_run_gets_all_its_games_or_none(runner, monkeypatch):
    db, run_id = runner.db, new_run(runner.db)
    write, written = db.run, []

    def full_disk(sql, *args):
        written.append(sql.startswith("INSERT INTO games"))
        if written[-1] and sum(written) == 8:
            raise OSError("disk full")
        return write(sql, *args)
    monkeypatch.setattr(db, "run", full_disk)
    runner._prepare_next()
    assert games(db, run_id) == 0
    run = db.one("SELECT status, note FROM runs WHERE id=?", run_id)
    assert run["status"] == "failed" and "disk full" in run["note"]


def test_games_of_a_cut_off_try_are_replaced(runner):
    db, run_id = runner.db, new_run(runner.db)
    for idx in range(7):        # what a stop in the middle left behind before games were written together
        db.run("INSERT INTO games(run_id,idx,seed,hero,seats,status) VALUES(?,?,1,0,'[]','waiting')", run_id, idx)
    runner._prepare_next()
    assert games(db, run_id) == 20


def test_a_broken_run_does_not_hold_up_the_next(runner, monkeypatch):
    db, broken, fine = runner.db, new_run(runner.db), new_run(runner.db)
    prepare = runner.prepare
    monkeypatch.setattr(runner, "prepare", lambda r: prepare(r) if r["id"] == fine else {}["surprise"])
    runner._prepare_next()
    runner._prepare_next()
    assert [db.one("SELECT status FROM runs WHERE id=?", i)["status"] for i in (broken, fine)] == ["failed", "running"]


def test_a_run_waits_for_an_engine_that_is_away(runner, monkeypatch):
    run_id = new_run(runner.db)

    def away(*_):
        raise httpx.ConnectError("no route")
    monkeypatch.setattr(runner.engine, "check", away)
    with pytest.raises(httpx.HTTPError):
        runner._prepare_next()
    assert runner.db.one("SELECT status FROM runs WHERE id=?", run_id)["status"] == "preparing"


def test_a_deleted_run_gets_no_games(runner):
    db, run_id = runner.db, new_run(runner.db)
    run = db.one("SELECT * FROM runs WHERE id=?", run_id)
    db.run("DELETE FROM runs WHERE id=?", run_id)
    runner.prepare(run)
    assert games(db, run_id) == 0


def test_writing_together(tmp_path):
    db = DB(str(tmp_path / "t.db"))
    with pytest.raises(ZeroDivisionError), db.together():
        db.set_setting("a", 1)
        1 / 0
    assert db.get_setting("a") is None
    other = threading.Thread(target=db.set_setting, args=("b", 2))
    with pytest.raises(ZeroDivisionError), db.together():
        with db.together():
            db.set_setting("a", 1)
        other.start()       # has to wait, so it is not undone with the rest
        time.sleep(.05)
        1 / 0
    other.join()
    assert db.get_setting("a") is None and db.get_setting("b") == 2


def test_numbers_from_the_stack(monkeypatch):
    from app.stack import number
    for text, wanted in (("6", 6), (" 0 ", 0), ("", 4), ("24", 4), ("-1", 4), ("four", 4)):
        monkeypatch.setenv("SYNC_HOUR", text)
        assert number("SYNC_HOUR", 4, 0, 23) == wanted
