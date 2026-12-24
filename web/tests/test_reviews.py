import json

from app import library as lb
from app.reviews import choice_of
from tests.test_app import dk, info, main, web  # noqa: F401  (web is a fixture)
from tests.test_library import lib, load_matches, play  # noqa: F401
from tests.test_matches import VIDEO


def test_a_frame_finds_its_choice():
    cards = {"1": {"name": "Zap"}, "2": {"name": "Forest"}, "3": {"name": "Zap"}}
    def frame(kind, focus=(), seat=0, **kw):
        return {"turn": 3, "kind": kind, "seat": seat, "focus": list(focus), "cards": {}, "zones": {}, **kw}
    frames = [{**frame("turn"), "cards": cards}, frame("land", ["2"]), frame("cast", ["1"]), frame("cast", ["3"]), frame("attack", ["9"]),
              frame("ability", ["a1"], zones={"stack": [{"id": "a1", "source": "2"}]})]

    def choice(n, decision, chosen, card=None, kind=None):
        return {"n": n, "seat": "Seat1", "decision": decision, "state": {"turn": 3}, "chosen": chosen,
                "options": [{"id": 0, "text": "Pass"}, {"id": 1, "card": card, "kind": kind}]}
    choices = [choice(1, "play", 1, "Forest", "land"), choice(2, "play", 1, "Zap", "spell"), choice(3, "play", 0), choice(4, "play", 1, "Zap", "spell"),
               choice(5, "attack", {}), choice(6, "attack", {"9": "1"}), choice(7, "play", 1, "Forest", "ability")]
    found = [choice_of(frames, n, choices, {"Seat1": 0}) for n in range(6)]
    assert found == [None, 1, 2, 4, 6, 7]
    assert choice_of(frames, 2, choices[:3], {"Seat1": 0}) is None      # one of the two casts is missing, so it could be either


def test_a_frame_named_by_the_record_settles_it():
    cards = {"1": {"name": "Zap"}, "2": {"name": "Imp"}}
    def frame(kind, focus=(), source=None):
        zones = {"stack": [{"id": focus[0], "source": source}]} if source else {}
        return {"turn": 3, "kind": kind, "seat": 0, "focus": list(focus), "cards": {}, "zones": zones}
    frames = [{**frame("turn"), "cards": cards}, frame("cast", ["1"]), frame("cast", ["1"]), frame("cast", ["2"]), frame("resolve", ["2"]),
              frame("ability", ["a1"], "2"), frame("resolve", ["2"]), frame("ability", ["a2"], "2"), frame("ability", ["a3"], "2")]

    def play(n, at, card):
        return {"n": n, "frame": at, "seat": "Seat1", "decision": "play", "state": {"turn": 3}, "chosen": 1, "options": [{"id": 1, "card": card, "kind": "spell"}]}

    def aim(n, at, **kw):
        return {"n": n, "frame": at, "seat": "Seat1", "decision": "choose", "choose_kind": "target", "state": {"turn": 3}, "source": {"name": "Imp"}, "chosen": [1], **kw}
    # the second Zap was a copy that nobody chose to cast; two triggers at once can't be told apart
    choices = [play(1, 0, "Zap"), play(2, 2, "Imp"), aim(3, 2, play=2), aim(4, 3), aim(5, 6), aim(6, 6)]
    assert [choice_of(frames, n, choices, {"Seat1": 0}) for n in range(9)] == [None, 1, None, 2, None, 4, None, None, None]


def test_review_is_kept_with_the_match(web, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(dk, "lookup_cards", lambda names: [{**info(n), "type_line": "Artifact"} for n in names])
    run = play(web, "Mine", 1)
    game = run["game_list"][0]
    path = f"/api/matches/forge:{game['id']}/review"
    assert web.get(path).json() == {"score": None, "notes": []}
    assert web.put(path, json={"score": 2}).json()["score"] == 2 and web.put(path, json={"score": 7}).status_code == 422
    notes = web.post(path + "/notes", json={"kind": "bad", "text": "Too early", "better": "Wait a turn", "seat": 0, "step": 1}).json()["notes"]
    assert notes[0]["about"] == "Mine 0 casts it" and notes[0]["turn"] == 1
    web.post(path + "/notes", json={"kind": "other", "text": "Slow game"})
    for wrong in ({"kind": "bad", "text": " "}, {"kind": "bad", "text": "x", "step": 999}, {"kind": "bad", "text": "x", "seat": 9}):
        assert web.post(path + "/notes", json=wrong).status_code == 400
    n = notes[0]["id"]
    changed = web.put(f"{path}/notes/{n}", json={"kind": "missed", "text": "Too late", "seat": 1, "step": 1}).json()["notes"]
    assert [(x["kind"], x["text"], x["step"]) for x in changed] == [("other", "Slow game", None), ("missed", "Too late", 1)]
    assert web.put(f"{path}/notes/99999", json={"kind": "bad", "text": "x"}).status_code == 404
    assert web.get("/api/matches/forge:99999/review").status_code == 404
    ours = main.library.one("SELECT id FROM matches WHERE app_id=? ORDER BY added DESC", f"forge:{game['id']}")["id"]
    assert not main.library.one("SELECT 1 FROM training WHERE id=?", ours)
    web.delete(f"/api/runs/{run['id']}")
    main.library.sync()
    file = tmp_path / "copy.db"
    file.write_bytes(web.get("/api/library/matches.db").content)
    with load_matches.Library(file) as data:
        assert ours not in {m.id for m in data.matches(cut_off=True)}
        [m] = [m for m in data.matches(score=[1, 2], cut_off=True) if m.id == ours]
        assert m.info["score"] == 2 and m.info["judge_score"] is None and [x["text"] for x in m.notes] == ["Slow game", "Too late"]
        assert ours in {m.id for m in data.matches(noted=True, max_score=2, cut_off=True)}
    r = web.get("/api/library").json()
    assert r["reviewed"] >= 1 and r["scores"]["2"] >= 1
    assert web.delete(f"/api/matches/forge:{game['id']}/review/notes/{n}").status_code == 404        # the app no longer has the match


def test_notes_outlive_a_second_reading(web, monkeypatch):  # noqa: F811
    monkeypatch.setattr(dk, "lookup_cards", lambda names: [info(n) for n in names])
    folder = main.matches.videos
    folder.mkdir(exist_ok=True)
    path = folder / "rev1.json"
    path.write_text(json.dumps(VIDEO))
    web.post("/api/matches/video:rev1/review/notes", json={"kind": "good", "text": "Nice", "step": 2, "seat": 0})
    mage = "/api/matches/mage:mage-bench-game_20260210_074307/review"
    frames = web.get("/api/matches/mage:mage-bench-game_20260210_074307").json()["replay"]["frames"]
    step = next(i for i, f in enumerate(frames) if f["kind"] == "cast")
    web.post(mage + "/notes", json={"kind": "bad", "text": "Why?", "step": step})
    path.write_text(json.dumps({**VIDEO, "winner": "Bo"}))
    main.library.sync()
    assert web.get("/api/matches/video:rev1/review").json()["notes"][0]["text"] == "Nice"
    path.unlink()
    main.library.sync()
    with load_matches.Library(main.library.path) as data:
        m = next(m for m in data.matches(source="mage") if m.id.endswith("20260210_074307"))
        [c] = [c for c in m.choices() if c["notes"]]
        assert c["notes"][0]["text"] == "Why?" and m.notes[0]["moment"]["cards"][0] == next(o["card"] for o in c["options"] if o["id"] == c["chosen"])


def test_how_much_the_ai_knows(web, lib):  # noqa: F811
    run = play(web, "Knows", 1)
    g = main.db.one("SELECT id, seats FROM games WHERE run_id=?", run["id"])
    seats = json.loads(g["seats"])
    seats[0].update(ai_knows=97, ai_weak=["Ghostway"])
    seats[1].update(ai_knows=None, ai_weak=[])          # an engine that cannot say
    main.db.run("UPDATE games SET seats=? WHERE id=?", json.dumps(seats), g["id"])
    lib.sync()
    got = lib.all("SELECT ai_knows, ai_weak FROM seats s JOIN matches m ON m.id=s.match_id WHERE m.app_id=? ORDER BY seat", f"forge:{g['id']}")
    assert got[0] == {"ai_knows": 97, "ai_weak": '["Ghostway"]'} and got[1] == {"ai_knows": None, "ai_weak": None}
    assert isinstance(lib, lb.Library)
