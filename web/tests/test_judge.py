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
    card("Island", "Basic Land - Island"), card("Swamp", "Basic Land - Swamp"), card("Bear", "Creature - Bear", "{1}{U}", cmc=2),
    card("Trick", "Instant", "{U}", "Counter target spell.", 1), card("Tivit, Seller of Secrets", "Legendary Creature - Sphinx Rogue", "{3}{W}{U}{B}", cmc=6),
    card("Ring Sight", "Sorcery", "{1}{U}{B}", RING_SIGHT, 3)]}


def game(hand=(), field=(), after=(), found=False, lands_played=1):
    """Two turns: Ana casts Ring Sight in the first and passes with `after` untapped, then it is Bo's turn."""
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
    held, table, library, spell = make(hand, 10), make([*field, *after], 30), make(["Bear", "Island"], 50), make(["Ring Sight"], 70)
    zones = {"0/hand": held + spell, "0/battlefield": table, "0/library": library, "0/command": [], "stack": []}

    def frame(kind, text, turn=1, active=0, focus=(), **z):
        return {"turn": turn, "phase": "MAIN1", "active": active, "seat": active, "kind": kind, "text": text, "focus": list(focus),
                "cards": {}, "zones": {k.replace("_", "/"): v for k, v in z.items()}, "players": {}}
    r["frames"] = [{**frame("turn", "Turn 1: Ana"), "cards": cards, "zones": zones, "players": {"0": {"life": 40}, "1": {"life": 40}}},
                   *[frame("land", "Ana plays Island", focus=["30"]) for _ in range(lands_played)],
                   {**frame("cast", "Ana casts Ring Sight", focus=["70"], stack=spell), "zones": {"stack": spell, "0/hand": held}},
                   {**frame("resolve", "Ring Sight resolves", focus=["70"]), "zones": {
                       "stack": [], "0/graveyard": spell, **({"0/library": library[1:], "0/hand": held + library[:1]} if found else {})}},
                   frame("turn", "Turn 2: Bo", 2, 1)]
    return r


def titles(replay, source="forge"):
    return [(c["kind"], c["title"]) for c in jd.quick(replay, source, FACTS.get)]


def test_a_search_that_finds_nothing():
    [c] = jd.quick(game(), "forge", FACTS.get)
    assert c["title"] == "Ring Sight finds no card" and c["kind"] == "missed" and c["step"] == 3 and "Ana controlled none" in c["why"]
    assert titles(game(field=["Tivit, Seller of Secrets"])) == [("unclear", "Ring Sight finds no card")]
    assert titles(game(found=True)) == []


def test_lands_and_mana():
    assert titles(game(["Swamp"], found=True, lands_played=0)) == [("missed", "Ana doesn't play a land")]
    assert titles(game(["Swamp"], found=True)) == []
    assert titles(game(["Bear"], after=["Island", "Swamp"], found=True)) == [("missed", "Ana could have cast Bear")]
    assert titles(game(["Bear"], after=["Swamp", "Swamp"], found=True)) == []            # no blue
    assert titles(game(["Bear", "Trick"], after=["Island", "Swamp"], found=True)) == []   # may be holding up the instant
    assert titles(game(found=True, lands_played=2), "video") == [("illegal", "Ana plays 2 lands in one turn")]
    assert titles(game(found=True, lands_played=2)) == []


def test_every_recorded_match_can_be_written_up():
    for path in sorted((mt.Path(__file__).parents[2] / "dataset/games/mage-bench").glob("*.gz"))[::9]:
        replay = mt.from_choices(mt.read_lines(path))
        jd.quick(replay, "mage", FACTS.get)
        text = jd.write_up({"source": "mage", "replay": replay, "players": [{"commander": []}] * 4}, FACTS.get)
        assert f"[{len(replay['frames']) - 1}]" in text and len(text) < jd.MAX_TEXT


def test_review(web, monkeypatch):  # noqa: F811
    monkeypatch.setattr(dk, "lookup_cards", lambda names: [info(n) for n in names])
    main.matches.videos.mkdir(exist_ok=True)
    (main.matches.videos / "judged.json").write_text(json.dumps(VIDEO))
    path, asked = "/api/matches/video:judged/judge", []

    def ask(task, prompt, schema, system=""):
        asked.append((task, prompt, system))
        good = {"step": 3, "player": "Bo", "kind": "illegal", "card": "Zap", "title": "Bad zap", "why": "Because.", "sure": True}
        return Answer({"summary": "A short game.", "findings": [good, {**good, "step": 999}, {**good, "card": "Not Here"}],
                       "cleared": [{"id": "nope", "why": ""}]}, "some-model", {"input": 5, "output": 2})
    monkeypatch.setattr(main.match_judge.llm, "ask", ask)
    before = web.get(path).json()
    assert before["review"] is None and before["checks"] == [] and before["tokens"] is not None
    assert web.post(path).status_code == 202
    done = settle(web, path)
    assert done["error"] is None and [f["title"] for f in done["review"]["findings"]] == ["Bad zap"] and done["review"]["dropped"] == 2
    assert done["review"]["model"] == "some-model" and not done["review"]["cleared"]
    assert asked[0][0] == "judge" and "Bo zaps Boss" in asked[0][1] and "from a video" in asked[0][1]
    changed = json.loads(json.dumps(VIDEO))
    changed["plays"].pop()
    (main.matches.videos / "judged.json").write_text(json.dumps(changed))      # read again: the old review no longer fits
    assert web.get(path).json()["review"] is None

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
