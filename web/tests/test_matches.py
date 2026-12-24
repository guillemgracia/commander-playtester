import json
import time
from collections import Counter
from pathlib import Path

import pytest

from app import matches as mt
from tests.test_app import add, dk, info, main, wait, web  # noqa: F401  (web is a fixture)

LIBRARY = Path(__file__).parents[2] / "dataset/games/mage-bench"


def play_back(replay):
    """The table after the last frame, checking on the way that no card is in two places or unknown."""
    zones, cards, players = {}, {}, {}
    for f in replay["frames"]:
        cards.update(f["cards"])
        zones.update(f["zones"])
        for i, p in f["players"].items():
            players.setdefault(i, {}).update(p)
        ids = [e["id"] for z in zones.values() for e in z]
        assert len(ids) == len(set(ids)) and set(ids) <= set(cards), f["text"]
        assert isinstance(f["text"], str) and set(f["focus"]) <= set(cards)
    return {k: [cards[e["id"]]["name"] for e in z] for k, z in zones.items()}, players


@pytest.mark.parametrize("path", sorted(LIBRARY.glob("*.gz"))[::6], ids=lambda p: p.name[11:30])
def test_recorded_choices_end_as_recorded(path):
    lines = mt.read_lines(path)
    replay = mt.from_choices(lines)
    zones, players = play_back(replay)
    for p in lines[-1]["state"]["players"]:
        i = replay["seats"].index(p["name"])
        assert Counter(zones[f"{i}/battlefield"]) == Counter(c["name"] for c in p["battlefield"])
        assert Counter(zones[f"{i}/graveyard"]) == Counter(c["name"] for c in p["graveyard"])
        assert len(zones[f"{i}/hand"]) == p["hand_size"] and players[str(i)]["life"] == p["life"]


VIDEO = {
    "id": "youtube-abc", "winner": "Ana", "turns": 2, "eliminated": [{"seat": "Bo", "turn": 2}],
    "tags": {"source": {"site": "youtube", "channel": "Some Channel", "title": "Big game", "published": "2026-12-01", "url": "https://www.youtube.com/watch?v=abc"},
             "decks": [{"player": "Ana", "commander": ["Boss"], "bracket": 3}, {"player": "Bo", "commander": ["Chief"], "bracket": None}]},
    "plays": [
        {"turn": 1, "seat": "Ana", "action": "land", "cards": ["Forest"], "text": "Ana plays Forest.", "sure": True, "life": [],
         "changes": [{"seat": "Ana", "card": "Forest", "count": 1, "from": "hand", "to": "battlefield", "token": False}]},
        {"turn": 1, "seat": "Ana", "action": "cast", "cards": ["Boss"], "text": "Ana casts Boss.", "sure": True, "life": [],
         "changes": [{"seat": "Ana", "card": "Boss", "count": 1, "from": "command", "to": "battlefield", "token": False},
                     {"seat": "Ana", "card": "Goblin", "count": 2, "from": "none", "to": "battlefield", "token": True}]},
        {"turn": 2, "seat": "Bo", "action": "cast", "cards": ["Zap"], "text": "Bo zaps Boss.", "sure": False, "life": [{"seat": "Ana", "life": 37}],
         "changes": [{"seat": "Bo", "card": "Zap", "count": 1, "from": "hand", "to": "graveyard", "token": False},
                     {"seat": "Ana", "card": "Boss", "count": 1, "from": "battlefield", "to": "graveyard", "token": False},
                     {"seat": "Bo", "card": "", "count": 1, "from": "library", "to": "hand", "token": False}]}]}


def test_video_plays():
    replay = mt.from_plays(json.loads(json.dumps(VIDEO)), {"Zap": "Instant"})
    zones, players = play_back(replay)
    assert zones["0/battlefield"] == ["Forest", "Goblin", "Goblin"] and zones["0/graveyard"] == ["Boss"] and zones["1/graveyard"] == ["Zap"]
    assert players["0"]["life"] == 37 and players["1"]["lost"] and replay["winner"] == 0
    kinds = [(f["kind"], f["text"]) for f in replay["frames"]]
    assert ("cast", "Bo zaps Boss. (not certain)") in kinds and ("move", "Boss goes to Ana's graveyard") in kinds


def test_matches_api(web, monkeypatch):  # noqa: F811
    monkeypatch.setattr(dk, "lookup_cards", lambda names: [info(n) for n in names if n != "Nobody Knows"])
    ids = [add(web, f"Seat deck {i}") for i in range(4)]
    run = web.post("/api/runs", json={"deck_id": ids[0], "games": 1, "opponents": ids[1:], "ai": "heuristic", "opponent_ai": "heuristic"}).json()
    game = wait(web, run["id"])["game_list"][0]
    assert game["replay"]
    folder = main.matches.videos
    folder.mkdir(exist_ok=True)
    (folder / "abc.json").write_text(json.dumps(VIDEO))
    (folder / "bad.json").write_text("{}")
    r = web.get("/api/matches").json()
    assert r["counts"]["video"] == 1 and r["counts"]["mage"] == 43 and r["counts"]["forge"] >= 1
    assert [m["id"] for m in web.get("/api/matches?q=some+boss").json()["matches"]] == ["video:abc"]
    forge = web.get(f"/api/matches/forge:{game['id']}").json()
    assert forge["replay"]["frames"][1]["text"] == "Seat deck 0 casts it"
    assert forge["replay"]["frames"][1]["why"] == {"text": "It beat Seat deck 1's best card", "others": [{"name": "Waiting", "why": "5 points behind Seat deck 0"}]}
    assert play_back(forge["replay"])[0]["1/exile"]
    assert play_back(web.get("/api/matches/video:abc").json()["replay"])
    for bad in ("video:nope", "video:..%2Fx", "forge:999999", "x"):
        assert web.get("/api/matches/" + bad).status_code == 404
    assert web.get("/api/matches/video:bad").status_code == 422
    for _ in range(40):
        uids = web.post("/api/pictures", json={"names": ["New Card", "Nobody Knows"]}).json()["uids"]
        if uids:
            break
        time.sleep(.05)
    assert list(uids) == ["New Card"]
    web.delete(f"/api/runs/{run['id']}")
    assert web.get(f"/api/matches/forge:{game['id']}").status_code == 404 and not list(main.matches.replays.glob(f"{game['id']}-*"))


def test_ids_too_large_for_the_database(web):
    assert web.get(f"/api/matches/forge:{10 ** 30}").status_code == 404
