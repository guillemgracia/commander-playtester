import os, sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import score_player as sp

POINTS, CARDS = sp.read_scores()
FACTS = {"Island": {"text": "({T}: Add {U}.)", "mana": "U"}, "Arcane Signet": {"text": "{T}: Add one mana.", "mana": "Combo ColorIdentity"},
         "Counterspell": {"text": "Counter target spell.", "does": ["Counter"]}, "Rat King": {"text": "Create a Rat token.", "does": ["Token"]}}


def card(id, name, type, cost="", **more):
    return {"id": id, "name": name, "type": type, "cost": cost, **more}


def question(options, hand=(), mine=(), theirs=(), stack=(), active="Seat1", phase="MAIN1", life=40):
    def player(name, life, cards):
        return {"name": name, "life": life, "battlefield": list(cards), "graveyard": [], "command": []}
    return {"decision": "play", "seat": "Seat1", "cards": FACTS, "stack_items": list(stack),
            "state": {"active": active, "phase": phase, "stack": [i["name"] for i in stack], "hand": list(hand),
                      "players": [player("Seat1", 40, mine), player("Seat2", life, theirs)]},
            "options": [{"id": 0, "text": "Pass"}, *options]}


def play(id, name, *effects, target=None, kind="spell", forge=False, card_id=1, **more):
    o = {"id": id, "card": name, "card_id": card_id, "kind": kind, "effects": list(effects), "forge_would_play": forge, **more}
    return {**o, "target": target} if target else o


def choose(*a, **kw):
    return sp.decide(question(*a, **kw), POINTS, CARDS)


SIGNET, BEAR = card(20, "Arcane Signet", "Artifact", "{2}"), card(21, "Bear", "Creature - Bear", "{1}{G}", power=2, toughness=2)
DESTROY = {"type": "Destroy"}


def on(c, controller="Seat2"):
    return {"id": f"card:{c['id']}", "name": c["name"], "controller": controller}


def test_destroys_the_mana_rock_and_not_the_bear_or_its_own():
    got = choose([play(1, "Vindicate", DESTROY, target=on(BEAR)), play(2, "Vindicate", DESTROY, target=on(SIGNET)),
                  play(3, "Vindicate", DESTROY, target=on(card(30, "Arcane Signet", "Artifact"), "Seat1"))],
                 theirs=[SIGNET, BEAR], mine=[card(30, "Arcane Signet", "Artifact")])
    assert got["choice"] == 2 and "target makes mana +100" in got["why"]


def test_damage_must_kill_unless_it_wins():
    big = card(22, "Giant", "Creature - Giant", "{4}{R}", power=5, toughness=5)
    bolt = {"type": "DealDamage", "damage": "3"}
    options = [play(1, "Bolt", bolt, target=on(big)), play(2, "Bolt", bolt, target={"id": "player:1", "name": "Seat2"})]
    assert choose(options, theirs=[big])["choice"] == 0
    assert choose(options, theirs=[big], life=3)["choice"] == 2


def counter(controller, targets=(), cost="{1}{B}"):
    spell = {**card("stack:7", "Murder", "Instant", cost), "controller": controller, "kind": "spell", "effects": [DESTROY], "targets": list(targets)}
    o = play(1, "Counterspell", {"type": "Counter"}, target={"id": "stack:7", "name": "Murder", "controller": controller})
    return choose([o], stack=[spell], active="Seat2", mine=[BEAR])["choice"]


def test_counters_what_threatens_it_and_never_its_own_spell():
    assert counter("Seat2", [on(BEAR, "Seat1")]) == 1
    assert counter("Seat2") == 0          # cheap, and aimed at somebody else
    assert counter("Seat2", cost="{6}{B}{B}") == 1
    assert counter("Seat1", [on(BEAR, "Seat1")]) == 0


def test_keeps_mana_for_a_counterspell():
    hand = [card(1, "Bear", "Creature - Bear", "{1}{G}", power=2), card(2, "Counterspell", "Instant", "{U}{U}")]
    lands = [card(40 + i, "Island", "Basic Land - Island", tapped=False) for i in range(3)]
    bear = play(1, "Bear", {"type": "PermanentCreature"}, forge=True, source=hand[0])
    assert "keep mana -30" in choose([bear], hand=hand, mine=lands)["why"]
    assert "keep mana" not in choose([bear], hand=hand, mine=lands + [card(50, "Island", "Basic Land - Island", tapped=False)])["why"]


def test_board_wipe_counts_both_sides():
    wrath = play(1, "Wrath", {"type": "DestroyAll", "affects": "Creature"})
    others = [card(60 + i, "Bear", "Creature - Bear") for i in range(4)]
    assert choose([wrath], theirs=others)["choice"] == 1
    assert choose([wrath], theirs=others, mine=[BEAR, SIGNET])["choice"] == 0


def test_too_early_only_without_something_to_respond_to():
    o = [play(1, "Disenchant", DESTROY, target=on(SIGNET))]
    assert choose(o, theirs=[SIGNET], phase="UPKEEP")["choice"] == 0
    assert choose(o, theirs=[SIGNET])["choice"] == 1


def test_bounce_land_waits_for_another_land():
    sp_facts = {**FACTS, "Azorius Chancery": {"mana": "W U", "text": "This land enters tapped.\nWhen this land enters, return a land you control to its owner's hand."}}
    lands = [play(1, "Azorius Chancery", kind="land", source=card(1, "Azorius Chancery", "Land"))]
    for mine, want in (([], 0), ([card(9, "Island", "Basic Land - Island")], 1)):
        assert sp.decide({**question(lands, mine=mine), "cards": sp_facts}, POINTS, CARDS)["choice"] == want


def test_leaves_the_rest_to_forge():
    assert sp.decide({"decision": "attack"}, POINTS, CARDS) == {"forge": True}


@pytest.mark.parametrize("change", ["", "land | 5\nland | 6", "lnad | 5", "land | many"])
def test_mistakes_in_the_file_stop_it(tmp_path, change):
    (tmp_path / "scores.txt").write_text(change)
    with pytest.raises(SystemExit):
        sp.read_scores(tmp_path / "scores.txt")


@pytest.fixture
def known(monkeypatch):
    pair = (frozenset(["Bond"]), frozenset(["Blood"]))
    monkeypatch.setattr(sp, "combos", lambda: {"Bond": [pair], "Blood": [pair]})


BOND, BLOOD = card(70, "Bond", "Enchantment", "{3}{B}"), card(71, "Blood", "Enchantment", "{4}{B}")


def test_finishes_its_own_combo_even_when_forge_objects(known):
    bond = play(1, "Bond", {"type": "PermanentNoncreature"}, source=BOND, card_id=70)
    assert "combo finishes +300" in choose([bond], hand=[BOND], mine=[BLOOD])["why"]
    assert choose([bond], hand=[BOND])["choice"] == 0


def test_breaks_up_a_rivals_combo_first(known):
    dragon = card(72, "Dragon", "Creature - Dragon", "{4}{R}{R}", power=6, toughness=6)
    options = [play(1, "Vindicate", DESTROY, target=on(dragon)), play(2, "Vindicate", DESTROY, target=on(BOND))]
    assert choose(options, theirs=[dragon, BOND, BLOOD])["choice"] == 2
    assert choose(options, theirs=[dragon, BOND])["choice"] == 1


def test_holds_the_instant_of_a_combo_until_the_rest_is_there(known):
    bond = play(1, "Bond", {"type": "GainLife"}, forge=True, source={**BOND, "type": "Instant"}, card_id=70)
    assert choose([bond], hand=[BOND, BLOOD])["choice"] == 0
    assert "combo" not in choose([bond], hand=[BOND], mine=[BLOOD])["why"]


def test_knows_combos_of_three_and_both_names_of_a_card():
    three = [c for c in sp.combos()["Exquisite Blood"] if len(c) == 3]
    assert three
    assert any(len(s) == 2 for s in sp.combos()["Bruce Banner"][0])


def test_goes_round_a_complete_combo_one_step_at_a_time(known):
    drain = play(1, "Bond", {"type": "LoseLife"}, kind="ability", forge=True, source=BOND, card_id=70, used_this_turn=5)
    assert choose([drain], mine=[BOND, BLOOD])["choice"] == 1
    first = {**BOND, "id": "stack:1", "controller": "Seat1", "kind": "ability", "effects": [], "targets": []}
    assert choose([drain], mine=[BOND, BLOOD], stack=[first])["choice"] == 0
    assert choose([drain], mine=[BOND])["choice"] == 0


def test_a_price_in_creatures_or_mana_counts():
    ping = {"type": "DealDamage", "damage": "1"}
    token = card(80, "Soldier", "Token Creature - Soldier", power=1, toughness=1)
    o = play(1, "Goblin Bombardment", ping, kind="ability", target=on(token), text="Sacrifice a creature: Goblin Bombardment deals 1 damage to any target.")
    assert choose([o], theirs=[token])["choice"] == 0
    stone = card(81, "Mind Stone", "Artifact", "{2}")
    o = play(1, "Mind Stone", {"type": "Draw"}, kind="ability", forge=True, source=stone, text="{1}, {T}, Sacrifice Mind Stone: Draw a card.")
    q = question([o], hand=[BEAR, BEAR, BEAR], mine=[stone])
    q["cards"] = {**FACTS, "Mind Stone": {"text": "", "mana": "C"}}
    assert sp.decide(q, POINTS, CARDS)["choice"] == 0


def test_fetching_a_land_is_ramp_and_never_costs_more_than_it_gives():
    fetch = {"type": "ChangeZone", "from": "Library", "to": "Battlefield", "affects": "Forest,Plains"}
    lands = [card(100 + i, "Island", "Basic Land - Island") for i in range(28)]
    o = play(1, "Fabled Passage", fetch, kind="ability", forge=True, text="{T}, Sacrifice Fabled Passage: Search your library for a basic land card")
    assert "ramp +100" in choose([o])["why"]
    assert choose([o], mine=lands)["choice"] == 1


def test_heeds_what_forge_says():
    legend = card(1, "Hero", "Legendary Creature - Human", "{2}{W}", power=9, commander=True)
    o = play(1, "Hero", {"type": "PermanentCreature"}, source=legend, forge_says="WouldDestroyLegend")
    assert choose([o])["choice"] == 0
