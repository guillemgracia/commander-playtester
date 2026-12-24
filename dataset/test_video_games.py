import json

import pytest

import video_games as v

DECKS = {"Omnath, Locus of Creation": ["Misty Rainforest", "Forest", "Arbor Elf", "Island", "Harabaz Druid"],
         "Brudiclad, Telchor Engineer": ["Silverbluff Bridge", "Silver Myr", "Island"],
         "Garth One-Eye": ["Windswept Heath", "Savannah", "Underground Sea", "Rampant Growth"]}


def deck(commander, i):
    cards = [{"name": n, "qty": 1, "commander": n == commander, "game_changer": False} for n in [commander, *DECKS[commander]]]
    return {"source_id": str(i), "name": commander, "bracket": 4 if i == 0 else None, "cards": cards}


def game(plays=None):
    names = ["Jesse", "Gavin", "Prof"]
    turns = [("Jesse", "land", "Misty Rainforest"), ("Gavin", "land", "Silverbluff Bridge"), ("Prof", "land", "Windswept Heath"),
             ("Jesse", "cast", "Harabas Druid"), ("Gavin", "cast", "Silver Myr"), ("Prof", "cast", "Rampant Growth")] * 6
    plays = plays or [{"turn": i + 1, "seat": s, "action": a, "cards": [c], "text": "", "sure": True} for i, (s, a, c) in enumerate(turns)]
    return {"is_commander_game": True, "why": "", "winner": "Prof", "turns": 36, "plays": plays,
            "players": [{"name": n, "commander": [c]} for n, c in zip(names, DECKS)],
            "eliminated": [{"seat": "Gavin", "turn": 36}, {"seat": "Jesse", "turn": 36}]}


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    monkeypatch.setattr(v.dk, "lookup_cards", lambda names: [{"name": n, "colors": "WUBRG"} for n in names if n in DECKS])
    monkeypatch.setattr(v, "WORK", tmp_path / "work")
    monkeypatch.setattr(v, "SEEN", tmp_path / "work" / "seen.json")
    monkeypatch.setattr(v, "OUT", tmp_path / "out")
    (tmp_path / "work").mkdir()


def all_decks():
    return [deck(c, i) for i, c in enumerate(DECKS)]


def test_a_sound_game_is_verified_and_misspelled_cards_are_fixed():
    g = game()
    check, _ = v.verify(g, all_decks())
    assert check == {"status": "verified", "plays_ok": 1.0, "problems": [], "decklists": 3}
    assert g["plays"][3]["cards"] == ["Harabaz Druid"]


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


VIDEO = {"id": "abcdefghijk", "title": "T", "channel": "C", "published": "2026-12-01", "description": ""}
GAME_TALK = "I untap, play a land and attack you with the creature. " * 400


def run(monkeypatch, text, answer):
    monkeypatch.setattr(v, "api", lambda path, **k: {"transcript": text})
    monkeypatch.setattr(v, "linked_decks", lambda text: all_decks())

    async def reduce(*_): return answer
    monkeypatch.setattr(v, "reduce", reduce)
    return v.process(dict(VIDEO))


def test_verified_game_is_saved_with_tags(monkeypatch):
    assert run(monkeypatch, GAME_TALK, game()) == "verified"
    saved = json.loads((v.OUT / "abcdefghijk.json").read_text())
    assert saved["tags"]["source"]["url"] == "https://www.youtube.com/watch?v=abcdefghijk"
    assert [(d["bracket"], d["bracket_from"]) for d in saved["tags"]["decks"]][:2] == [(4, "creator"), (2, "estimated minimum")]
    assert len(saved["plays"]) == 36


def test_other_videos_are_deleted(monkeypatch):
    assert run(monkeypatch, "Welcome to my deck tech. " * 1000, None) == "not a game"
    assert run(monkeypatch, GAME_TALK, {"is_commander_game": False}) == "not a game"
    assert not list(v.WORK.glob("*.txt")) and not v.OUT.exists()


def test_doubtful_games_stay_on_the_pc(monkeypatch):
    assert run(monkeypatch, GAME_TALK, {**game(), "winner": ""}).startswith("needs review")
    assert (v.WORK / "review" / "abcdefghijk.json").exists() and not v.OUT.exists()
