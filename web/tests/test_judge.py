import json
import os
import time

from app import judge as jd
from tests.test_app import dk, info, main, web  # noqa: F401  (web is a fixture)
from tests.test_matches import VIDEO, mt


def card(name, line, cmc=0, text="", colors="", legal=True):
    return {"name": name, "type_line": line, "cmc": cmc, "text": text, "colors": colors, "legal": legal}


FACTS = {c["name"]: c for c in [
    card("Boss", "Legendary Creature - Human", 4, "Vigilance", "GU"), card("Chief", "Legendary Creature - Orc", 2, "", "R"),
    card("Forest", "Basic Land - Forest", colors="G"), card("Bear", "Creature - Bear", 2, colors="G"), card("Wall", "Creature - Wall", 1, "Defender", "G"),
    card("Giant", "Creature - Giant", 9, colors="G"), card("Zap", "Instant", 1, "Zap deals 3 damage to any target.", "R"),
    card("Explorer", "Creature - Scout", 2, "You may play an additional land on each of your turns.", "G"),
    card("Boots", "Artifact - Equipment", 2, "Equipped creature has haste.\nEquip {1}"), card("Ring", "Artifact", 1, "{T}: Add {C}{C}."),
    card("Coffers", "Land", 0, "{2}, {T}: Add {B} for each Swamp you control."), card("Cheap Giant", "Creature - Giant", 9, "This spell costs {1} less to cast for each land.", "G"),
    card("Dasher", "Creature - Goblin", 9, "Dash {1}{R}", "G"), card("Lotus", "Artifact", 0, "{T}, Sacrifice Lotus: Add three mana of any one color.", legal=False),
    card("Rites", "Enchantment", 3, "Each player may play an additional land on each of their turns.", "R"), card("Timely", "Enchantment", 3, "You may cast spells as though they had flash.", "G")]}


def play(turn, seat, action, name, to="battlefield", start="hand", **more):
    moves = [] if action not in ("land", "cast") else [{"seat": seat, "card": name, "count": 1, "from": start, "to": to, "token": False}]
    return {"turn": turn, "seat": seat, "action": action, "cards": [name], "text": "", "sure": True, "life": [], "changes": moves, **more}


def judged(*plays, **more):
    decks = [{"player": "Ana", "commander": ["Boss"]}, {"player": "Bo", "commander": ["Chief"]}]
    v = jd.judge_video({"tags": {"decks": decks}, "plays": list(plays), "eliminated": [], **more}, FACTS.get)
    return v["score"], [e["title"] for e in v["errors"]]


def skipped(rule, *plays):
    v = jd.judge_video({"tags": {"decks": [{"player": "Ana", "commander": ["Boss"]}, {"player": "Bo", "commander": ["Chief"]}]}, "plays": list(plays)}, FACTS.get)
    assert not v["errors"]
    return next(c["skipped"] for c in v["checks"] if c["rule"] == jd.CHECKS[rule])


LAND = play(1, "Ana", "land", "Forest")


def test_lands():
    assert judged(LAND) == (0, []) and judged(LAND, LAND) == (1, ["Ana plays land number 2 this turn"])
    assert judged(LAND, play(1, "Ana", "land", "Forest", sure=False))[0] == 0           # shown, but not counted
    assert judged(LAND, play(1, "Ana", "land", "Forest", issues=["odd"]))[0] == 0
    assert judged(play(1, "Ana", "land", "Forest", sure=False), LAND)[0] == 0           # the first one may not have happened
    assert skipped("land", LAND, play(1, "Ana", "cast", "Explorer"), LAND) == 1
    assert skipped("land", LAND, play(1, "Ana", "cast", "Never Heard Of"), LAND) == 1
    assert skipped("land", play(6, "Bo", "cast", "Rites"), play(7, "Ana", "land", "Forest"), play(7, "Ana", "land", "Forest")) == 1       # helps everybody


def test_timing():
    assert judged(LAND, play(1, "Bo", "cast", "Zap", "graveyard")) == (0, [])
    assert judged(LAND, play(1, "Bo", "cast", "Ring")) == (1, ["Bo casts Ring in Ana's turn"])
    assert judged(LAND, play(1, "Bo", "land", "Forest"))[1][0] == "Bo plays a land in Ana's turn"
    assert skipped("timing", play(1, "Bo", "cast", "Ring")) == 1             # nothing says whose turn it is
    assert skipped("timing", LAND, play(3, "Ana", "cast", "Timely"), play(4, "Bo", "attack", "Chief"), play(4, "Ana", "cast", "Bear")) == 2


def test_mana():
    assert judged(LAND, play(1, "Ana", "cast", "Bear")) == (0, [])           # a land may have gone unmentioned
    assert judged(LAND, play(1, "Ana", "cast", "Giant")) == (2, ["Ana can't have had the mana for Giant"])
    assert judged(play(20, "Ana", "land", "Forest"), play(20, "Ana", "cast", "Giant")) == (0, [])
    for name in ("Cheap Giant", "Dasher"):
        assert skipped("mana", LAND, play(1, "Ana", "cast", name)) == 1
    late = [play(t, "Ana", "land", "Forest") for t in (1, 5, 9, 10, 11, 12)]             # alone at the table from turn 9 on
    assert judged(play(1, "Bo", "other", "Forest"), *late, play(13, "Ana", "cast", "Giant"))[0] == 0
    assert skipped("mana", play(1, "Ana", "land", "Coffers"), play(1, "Ana", "cast", "Giant")) == 1
    assert skipped("mana", LAND, play(1, "Ana", "cast", "Giant", start="graveyard")) == 1
    boss = play(1, "Ana", "cast", "Boss", start="command")
    assert judged(LAND, {**boss, "turn": 5}, {**boss, "turn": 9}, {**boss, "turn": 11}, play(12, "Bo", "attack", "Chief")) == (2, ["Ana can't have had the mana for Boss"])     # 4, 6, then 8 mana
    assert [jd.makes(FACTS[n]) for n in ("Forest", "Ring", "Lotus", "Bear")] == [1, 2, 3, 0]


def test_attacks():
    bear = play(5, "Ana", "cast", "Bear")
    assert judged(bear, play(5, "Ana", "attack", "Bear")) == (1, ["Bear attacks in the turn it came into play"])
    assert judged(bear, play(7, "Ana", "attack", "Bear")) == (0, []) and judged(play(7, "Ana", "attack", "Wall"))[0] == 1
    assert skipped("attack", play(3, "Ana", "cast", "Boots"), bear, play(5, "Ana", "attack", "Bear")) == 1


def test_players_who_are_out_and_decks():
    assert judged(LAND, play(5, "Ana", "attack", "Boss"), eliminated=[{"seat": "Ana", "turn": 3}]) == (2, ["Ana still plays after being out"])
    assert judged(play(3, "Bo", "attack", "Chief", life=[{"seat": "Ana", "life": -2}]), play(5, "Ana", "land", "Forest")) == (2, ["Ana still plays at -2 life"])
    assert judged(play(9, "Ana", "cast", "Chief")) == (2, ["Chief doesn't belong in Ana's deck"])
    assert judged(play(9, "Ana", "cast", "Lotus")) == (2, ["Lotus is not legal in Commander"])
    assert skipped("deck", play(2, "Bo", "cast", "Zap", "graveyard"), play(9, "Ana", "cast", "Zap", "graveyard")) == 1      # Bo's card, maybe
    assert judged(play(1, "Nobody", "other", "Forest")) == (None, [])


def test_judges_by_itself(web, monkeypatch):  # noqa: F811
    monkeypatch.setattr(dk, "lookup_cards", lambda names: [info(n, type_line="Basic Land - Forest" if "Forest" in n else "Creature", cmc=1) for n in names])
    text = json.dumps(VIDEO)
    for name in ("Forest", "Boss", "Chief", "Zap"):         # names that no other test has given other facts
        text = text.replace(f'"{name}"', f'"Judged {name}"')
    video, clean = json.loads(text), text
    video["plays"].insert(1, video["plays"][0])
    path, url = main.matches.videos / "judged.json", "/api/matches/video:judged"
    path.write_text(json.dumps(video))
    main.db.run("INSERT INTO judgements VALUES('video:judged','x',2,'some-model',?,'{}')", time.time())
    judge = jd.Judge(main.db, main.matches)
    assert main.db.one("SELECT score FROM judgements_ai WHERE match_id='video:judged'")["score"] == 2 and main.matches.score("video:judged") is None

    def listed():
        return {m["id"]: m["score"] for m in web.get("/api/matches?limit=100").json()["matches"]}
    judge.sweep()
    scores = listed()
    assert scores["video:judged"] == 1, web.get(url + "/judge").json()
    assert {s for m, s in scores.items() if m.startswith("mage:")} == {0}
    v = web.get(url + "/judge").json()
    steps = [f for f in web.get(url).json()["replay"]["frames"] if f.get("play") == v["errors"][0]["play"]]
    assert v["score"] == 1 and v["errors"][0]["title"] == "Ana plays land number 2 this turn" and steps[0]["kind"] == "land"
    path.write_text(clean)          # read again
    os.utime(path, (time.time() + 5, time.time() + 5))
    assert listed()["video:judged"] is None
    assert web.get(url + "/judge").json()["score"] == 0
    engine = web.get("/api/matches/" + next(m for m in scores if m.startswith("mage:")) + "/judge").json()
    assert engine == {"score": 0, "errors": [], "engine": "XMage"}
    for bad in ("video:nope", "mage:nope", "forge:999999", "video:..%2Fx", "x"):
        assert web.get(f"/api/matches/{bad}/judge").status_code == 404
    path.unlink()
    main.db.run("DELETE FROM judgements")


def test_every_play_has_its_step():
    replay = mt.from_plays(json.loads(json.dumps(VIDEO)), {"Zap": "Instant"})
    assert {f.get("play") for f in replay["frames"]} >= {0, 1, 2}


def asked(*plays, listed=(), know=lambda n: None, **more):
    decks = [{"player": n, "commander": []} for n in ("Ana", "Bo", "Cy", "Di")]
    return [g["text"] for g in jd.gaps({"tags": {"decks": decks}, "plays": list(plays), "eliminated": [], **more}, know, listed)]


def test_signs_of_a_skipped_play():
    bear, hit = play(1, "Ana", "cast", "Bear"), play(1, "Ana", "attack", "Bear")
    assert asked(bear, hit) == [] and "attacks with Bear" in asked(hit, hit)[0] and len(asked(hit, hit)) == 1
    assert asked({**hit, "sure": False}) == [] and asked(play(1, "Ana", "attack", "Bear Token")) == []
    move = {"seat": "Ana", "card": "Bear", "count": 1, "from": "graveyard", "to": "battlefield", "token": False}
    back = play(1, "Bo", "ability", "Ring", changes=[move])
    ring = play(1, "Bo", "cast", "Ring")
    assert "comes from a graveyard" in asked(ring, back)[0] and asked(ring, back, hit)[1:] == []      # reanimated: it may attack
    assert asked(bear, ring, back) == []                                                              # it died unnoticed, or was seen
    mill = play(1, "Ana", "other", "Ring", changes=[{**move, "card": "", "from": "library", "to": "graveyard", "count": 4}])
    assert asked(ring, mill, back) == []
    assert "uses Ring" in asked(play(1, "Bo", "ability", "Ring"))[0]
    assert asked(play(1, "Bo", "ability", "Ring"), know=lambda n: {"text": "Cycling {2}"}) == []
    zap = play(1, "Bo", "cast", "Zap", "graveyard", text="Destroys Great Whale")
    assert "involves Great Whale" in asked(zap, listed=["Great Whale", "Zap"])[0]
    assert asked(play(1, "Ana", "cast", "Great Whale"), zap, listed=["Great Whale"]) == []
    def at(n, **more): return play(1, "Ana", "land", "Forest", life=[{"seat": "Bo", "life": n}], **more)
    assert "from 40 to 30" in asked(at(40), at(30))[0] and asked(at(40), hit, bear, at(30))[1:] == [] and asked(at(40), at(30, text="Bo pays 10 life")) == []


def test_turns_missing_from_the_order():
    def game(order, **more): return asked(*(play(t, n, "land", "Forest") for t, n in enumerate(order, 1)), **more)
    A, B, C, D = "Ana", "Bo", "Cy", "Di"
    assert game([A, B, C, D] * 3) == []
    missing = game([A, B, C, D, A, B, C, D, A, C, D, A, B, C])
    assert len(missing) == 1 and "Bo usually comes after Ana" in missing[0]
    assert game([A, B, C, D, A, B, C, D, A, C, D, A, C, D], eliminated=[{"seat": B, "turn": 8}]) == []
    twice = [A, B, C, D, A, B, C, D, A, A, B, C]
    assert len(game(twice)) == 1 and game(twice, know=lambda n: {"text": "Take an extra turn after this one."}) == []
    assert asked(play(1, A, "land", "Forest"), play(4, D, "land", "Forest")) == ["There is no play in turns 2 to 3."]
    v = jd.judge_video({"tags": {"decks": [{"player": n, "commander": []} for n in (A, B)]}, "plays": [play(1, A, "land", "Forest"), play(9, B, "land", "Forest")]}, FACTS.get)
    assert v["score"] == 0                                                 # a gap is not an error


