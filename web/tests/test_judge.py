import json

from app import judge as jd, matches as mt
from app.llm import Answer, Blocked
from tests.test_app import dk, info, main, web  # noqa: F401  (web is a fixture)
from tests.test_matches import VIDEO

RING_SIGHT = ("The Ring tempts you. Search your library for a card that shares a color with a legendary creature you control, "
              "reveal it, put it into your hand, then shuffle.")


def card(name, line, mana="", text="", cmc=0, **more):
    return {"name": name, "type_line": line, "mana": mana, "text": text, "cmc": cmc, "power": None, "toughness": None, **more}


FACTS = {c["name"]: c for c in [
    card("Island", "Basic Land - Island"), card("Bear", "Creature - Bear", "{1}{U}", cmc=2),
    card("Ring Sight", "Sorcery", "{1}{U}{B}", RING_SIGHT, 3)]}


def game(found=False, lands_played=1):
    """Two turns: Ana casts Ring Sight in the first, then it is Bo's turn."""
    r = {"seats": ["Ana", "Bo"], "winner": None, "unknown": []}
    cards, ids = {}, {}

    def make(names, start):
        out = []
        for k, n in enumerate(names):
            i = str(start + k)
            cards[i] = {"name": n, "type": FACTS[n]["type_line"]}
            ids[i] = n
            out.append({"id": i})
        return out
    held, table, library, spell = [], [], make(["Bear", "Island"], 50), make(["Ring Sight"], 70)
    zones = {"0/hand": held + spell, "0/battlefield": table, "0/library": library, "0/command": [], "stack": []}

    def frame(kind, text, turn=1, active=0, focus=(), **z):
        return {"turn": turn, "phase": "MAIN1", "active": active, "seat": active, "kind": kind, "text": text, "focus": list(focus),
                "cards": {}, "zones": {k.replace("_", "/"): v for k, v in z.items()}, "players": {}}
    r["frames"] = [{**frame("turn", "Turn 1: Ana"), "cards": cards, "zones": zones, "players": {"0": {"life": 40}, "1": {"life": 40}}},
                   *[frame("land", "Ana plays Island", focus=["51"]) for _ in range(lands_played)],
                   {**frame("cast", "Ana casts Ring Sight", focus=["70"], stack=spell), "zones": {"stack": spell, "0/hand": held}},
                   {**frame("resolve", "Ring Sight resolves", focus=["70"]), "zones": {
                       "stack": [], "0/graveyard": spell, **({"0/library": library[1:], "0/hand": held + library[:1]} if found else {})}},
                   frame("turn", "Turn 2: Bo", 2, 1)]
    return r


def test_hints():
    assert jd.hints(game(), "forge", FACTS.get) == ["[3] Ring Sight searches a library, but no card left one"]
    assert jd.hints(game(found=True), "forge", FACTS.get) == []
    assert jd.hints(game(found=True, lands_played=2), "video", FACTS.get) == ["[2] Ana plays 2 lands in one turn"]
    assert jd.hints(game(found=True, lands_played=2), "forge", FACTS.get) == []


def test_score():
    def score(*errors):
        base = {"step": 1, "player": "Ana", "card": "Ring Sight", "title": "", "why": ""}
        return jd.checked({"summary": "", "errors": [{**base, "severity": s, "sure": sure} for s, sure in errors]}, game())["score"]
    assert [score(), score((1, True)), score((1, True), (2, True)), score((2, False)), score((1, True), (2, False))] == [0, 1, 2, 0, 1]


def test_every_recorded_match_can_be_written_up():
    for path in sorted((mt.Path(__file__).parents[2] / "dataset/games/mage-bench").glob("*.gz"))[::9]:
        replay = mt.from_choices(mt.read_lines(path))
        jd.hints(replay, "mage", FACTS.get)
        text = jd.write_up({"source": "mage", "replay": replay, "players": [{"commander": []}] * 4}, FACTS.get)
        assert f"[{len(replay['frames']) - 1}]" in text and len(text) < jd.MAX_TEXT


def test_review(web, monkeypatch):  # noqa: F811
    monkeypatch.setattr(dk, "lookup_cards", lambda names: [info(n) for n in names])
    main.matches.videos.mkdir(exist_ok=True)
    (main.matches.videos / "judged.json").write_text(json.dumps(VIDEO))
    path, asked = "/api/matches/video:judged/judge", []

    def ask(task, prompt, schema, system=""):
        asked.append((task, prompt, system))
        good = {"step": 3, "player": "Bo", "severity": 2, "card": "Zap", "title": "Bad zap", "why": "Because.", "sure": True}
        return Answer({"summary": "A short game.", "errors": [good, {**good, "step": 999}, {**good, "card": "Not Here"}]}, "some-model", {"input": 5, "output": 2})
    monkeypatch.setattr(main.match_judge.llm, "ask", ask)

    def score_in_list():
        return next(m["score"] for m in web.get("/api/matches?source=video").json()["matches"] if m["id"] == "video:judged")
    before = web.get(path).json()
    assert score_in_list() is None
    assert before["review"] is None and before["tokens"]
    assert web.post(path).status_code == 202
    done = settle(web, path)
    assert done["error"] is None and [x["title"] for x in done["review"]["errors"]] == ["Bad zap"] and done["review"]["dropped"] == 2
    assert done["review"]["model"] == "some-model" and done["review"]["score"] == 2 and score_in_list() == 2
    assert asked[0][0] == "judge" and "Bo zaps Boss" in asked[0][1] and "from a video" in asked[0][1]
    changed = json.loads(json.dumps(VIDEO))
    changed["plays"].pop()
    (main.matches.videos / "judged.json").write_text(json.dumps(changed))      # read again: the old review no longer fits
    assert web.get(path).json()["review"] is None and score_in_list() is None

    def blocked(*a, **k):
        raise Blocked("No key")
    monkeypatch.setattr(main.match_judge.llm, "ask", blocked)
    web.post(path)
    assert settle(web, path)["error"] == "No key"
    assert web.get("/api/matches/video:nope/judge").status_code == 404
    (main.matches.videos / "judged.json").unlink()


def settle(web, path):  # noqa: F811
    for _ in range(100):
        r = web.get(path).json()
        if not r["busy"]:
            return r
        jd.time.sleep(.05)
    raise AssertionError("still busy")
