import gzip
import json

from app import library as lb, misplays as mp
from tests.test_app import main, web  # noqa: F401  (web is a fixture)
from tests.test_library import lib, load_matches, play, rows_of  # noqa: F401

STATION = " Station (Tap another creature you control: Put charge counters equal to its power on this Spacecraft.)"
TEXT = {"Ship": "Station\n1+ | Something\n8+ | Flying"}


class Game:
    """Writes a record by hand. Seat1 is the one that is looked at, and Seat2 wins."""

    def __init__(self, winner="Seat2"):
        self.lines = [{"type": "game", "finished": True, "winner": winner, "seats": [{"name": "Seat1", "commander": ["Ship"]}, {"name": "Seat2", "commander": ["Boss"]}]}]

    def add(self, decision, turn, phase, chosen, life=40, alive=True, board=(), hand=(), seat="Seat1", active="Seat1", taken=None, mana=5, **kw):
        n = len(self.lines)
        me = {"name": "Seat1", "life": life, "battlefield": list(board), "commander_damage_taken": taken or {}, "mana_available": mana}
        self.lines.append({"type": "choice", "n": n, "frame": n + 1, "seat": seat, "decision": decision, "chosen": chosen,
                           "state": {"turn": turn, "phase": phase, "active": active, "stack": [], "hand": list(hand), "players": [me] * alive + [{"name": "Seat2", "life": 40}]}, **kw})
        return self

    def play(self, turn, options, chosen=0, **kw):
        return self.add("play", turn, "MAIN2", chosen, options=[{"id": 0, "text": "Pass"}, *({"id": i + 1, **o} for i, o in enumerate(options))], **kw)

    def attacked(self, attackers, blockers, chosen=None, **kw):
        return self.add("block", 9, "COMBAT_DECLARE_BLOCKERS", chosen or {}, active="Seat2", attackers=[{"attacking": "player:0", **a} for a in attackers], blockers=blockers, **kw)

    def after(self, alive):
        return self.add("play", 9, "MAIN2", 0, seat="Seat2", active="Seat2", alive=alive, options=[{"id": 0, "text": "Pass"}])

    def read(self):
        return mp.read(self.lines, TEXT.get)[0]


def creature(n, power, toughness, blocks=(), **kw):
    return {"id": n, "name": f"C{n}", "type": "Creature", "power": power, "toughness": toughness, "can_block": [str(b) for b in blocks], **kw}


def option(card, kind="spell", good=True, n=50, text=""):
    return {"card": card, "card_id": n, "kind": kind, "forge_would_play": good, "text": text}


def kinds(verdict):
    return [s["sign"] for s in verdict["signs"]]


def test_a_deadly_attack_that_could_be_blocked():
    big, wall = creature(1, 12, 12), creature(2, 1, 1, [1])
    v = Game().attacked([big], [wall], life=10).after(False).read()
    assert v["level"] == 2 and kinds(v) == ["block"] and v["signs"][0]["turn"] == 9 and "Blocking C1 with C2" in v["signs"][0]["text"]
    assert Game("Seat1").attacked([big], [wall], life=10).after(True).read()["signs"] == []                 # something else saved it
    assert Game().attacked([big], [wall], life=13).after(True).read()["signs"] == []
    assert Game().attacked([big], [wall], {"2": "1"}, life=10).after(False).read()["signs"] == []           # it did block
    def helpless(words, blockers, **kw):
        return Game().attacked([{**big, "keywords": words}], blockers, **{"life": 10, **kw}).after(False).read()["signs"] == []
    assert helpless(["Trample"], [wall]) and helpless(["Menace"], [wall]) and not helpless(["Menace"], [wall, creature(3, 1, 1, [1])])
    assert helpless(["Trample", "Double Strike"], [creature(2, 1, 13, [1])]) and not helpless(["Trample"], [creature(2, 1, 3, [1])])
    v = Game().attacked([{**big, "commander": True}], [wall], life=40, taken={"C1": 9}).after(False).read()
    assert kinds(v) == ["block"] and "21st" in v["signs"][0]["text"]
    # cut off right there: nobody knows
    g = Game(None).attacked([big], [wall], life=10)
    assert g.read()["signs"] == [] and g.read()["checks"][0]["unclear"] == 1


def test_only_the_blocks_it_takes_are_named():
    three = [creature(n, 5, 5) for n in (1, 2, 3)]
    v = Game().attacked(three, [creature(4, 1, 1, [1, 2, 3]), creature(5, 1, 1, [1, 2, 3])], life=12).after(False).read()
    assert kinds(v) == ["block"] and v["signs"][0]["text"].count(" with ") == 1
    assert Game().attacked(three, [creature(4, 1, 1, [1])], life=5).after(False).read()["signs"] == []


def test_mana_left_over():
    v = Game().play(1, [option("Rock"), option("Meh", good=False, n=51)]).read()
    assert v["level"] == 1 and kinds(v) == ["idle"] and "5 mana" in v["signs"][0]["text"] and "Meh" not in v["signs"][0]["text"]
    assert Game().play(1, [option("Rock")]).play(1, [option("Rock")], 1).read()["signs"] == []
    assert Game().play(1, [option("Zap")], hand=[{"id": 50, "name": "Zap", "type": "Instant"}]).read()["signs"] == []
    late = Game().play(1, [option("Flasher")])
    late.add("play", 2, "END_OF_TURN", 1, active="Seat2", options=[{"id": 0}, {"id": 1, **option("Flasher")}])
    assert late.read()["signs"] == []
    unrated = Game().play(1, [{"card": "Rock", "card_id": 50, "kind": "spell"}]).read()
    assert unrated["signs"] == [] and unrated["checks"][1]["unclear"] == 1


def test_a_land_matters_only_when_something_waits_for_it():
    land, lands = option("Island", "land"), [{"id": 70 + i, "name": "Island", "type": "Land"} for i in range(4)]
    assert kinds(Game().play(1, [land], board=lands, mana=4, hand=[{"id": 9, "name": "Giant", "type": "Creature", "cost": "{4}{G}"}]).read()) == ["idle"]
    assert Game().play(1, [land], board=lands, mana=4, hand=[{"id": 9, "name": "Elf", "type": "Creature", "cost": "{X}{G}"}]).read()["signs"] == []


def test_a_commander_that_stays_home():
    ship = option("Ship", good=False)
    def wait(turns, cast=None):
        g = Game()
        for t in range(1, turns + 1):
            g.play(t, [ship], int(t == cast))
        return g.read()
    assert wait(3)["signs"] == [] and kinds(wait(4)) == ["commander"] and wait(4)["level"] == 1
    assert wait(6, cast=4)["signs"] == [] and wait(8)["level"] == 2


def test_station_left_alone():
    use = option("Ship", "ability", False, 60, STATION)
    def leave(turns, charge=0, tapped=False, power=2):
        board = [{"id": 60, "name": "Ship", "type": "Artifact - Spacecraft", "counters": {"Charge": charge}}, creature(61, power, 2, tapped=tapped)]
        g = Game()
        for t in range(1, turns + 1):
            g.play(t, [use], board=board)
        return g.read()
    assert leave(2)["signs"] == [] and kinds(leave(3)) == ["ability"] and leave(3)["level"] == 1 and leave(5)["level"] == 2
    assert not any(leave(5, **kw)["signs"] for kw in ({"charge": 8}, {"tapped": True}, {"power": 0}))
    g = Game()
    for t in range(1, 6):
        g.play(t, [{**use, "card": "Unread Ship"}], board=[creature(61, 2, 2)])
    assert g.read()["signs"] == [] and g.read()["checks"][3]["unclear"] == 5


def test_old_records_say_nothing():
    g = Game().play(1, [option("Rock")])
    del g.lines[1]["frame"]
    assert mp.read(g.lines) == []


def test_marks_reach_the_lists(web, lib, monkeypatch):  # noqa: F811
    run = play(web, "Played", 2)
    first, second = run["game_list"]
    lib.sync()
    rows = {r["app_id"]: r["id"] for r in rows_of(lib, run)}
    old, new = rows[f"forge:{first['id']}"], rows[f"forge:{second['id']}"]
    assert lib.played(old)["reason"] == "old record"            # the stand-in engine writes no frames
    lib.con.execute("INSERT INTO reviews VALUES(?,1,5)", (new,))
    g = Game()
    for t in range(1, 9):
        g.play(t, [option("Ship")])
    names = [f"Seat{i}" for i in range(1, 5)]
    g.lines[0].update(turns=9, winner=names[second["hero"] - 1], seats=[{"name": n, "commander": ["Ship"] if i == second["hero"] else []} for i, n in enumerate(names)])
    for c in g.lines[1:]:
        c["seat"] = c["state"]["active"] = c["state"]["players"][0]["name"] = names[second["hero"]]
    raw = gzip.compress("\n".join(map(json.dumps, g.lines)).encode())
    lib._record(new, "choices", (8, 8, 0), raw)
    lib.con.executescript("DROP TABLE misplays; PRAGMA user_version=2;")         # the file as version 2 left it
    lib.con.close()
    lib = lb.Library(main.db, main.matches, main.engine, lib.path)
    lib.sync()
    assert lib.error is None and lib.levels() == {new: 2} and lib.one("SELECT score FROM reviews WHERE match_id=?", new) == {"score": 1}
    monkeypatch.setattr(main, "library", lib)
    monkeypatch.setattr(main.matches, "levels", lib.levels)
    assert [m["id"] for m in web.get("/api/matches?play=2").json()["matches"]] == [f"forge:{second['id']}"]
    assert [x["play"] for x in web.get(f"/api/runs/{run['id']}").json()["game_list"]] == [None, 2]
    with load_matches.Library(lib.path) as data:
        seat = next(m for m in data.matches(cut_off=True) if m.id == new).seats[second["hero"]]
        assert seat["ai_level"] == 2 and seat["ai_signs"][-1]["sign"] == "commander"
    monkeypatch.setattr(mp, "RULES", "signs 0")
    lib.sync()
    assert {r["rules"] for r in lib.all("SELECT rules FROM misplays")} == {"signs 0"}
    assert web.get(f"/api/library/played/forge:{10 ** 30}").json()["reason"] == "no record"
    assert web.get("/api/library/played/mage:x").json()["seats"] == []
