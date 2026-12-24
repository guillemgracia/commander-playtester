"""Signs that an AI played a Forge match badly, read from the choices it was offered. Plain rules, no LLM.

This is not the judge: the judge asks whether plays were legal, this asks whether they were sensible. It looks for four
things that a person would call a mistake without knowing the deck:

  block      a deadly attack that a block could have survived
  idle       a turn ended with mana left and a spell in hand that Forge's own rules rated worth playing, or without the land it needed
  commander  the commander could be cast on several turns, and wasn't
  ability    a key ability could be used on several turns, and wasn't

A sign is given only when the record proves it. What the record can't settle is counted as "unclear" instead.
"""
import re
from collections import defaultdict

RULES = "signs 1"            # raise the number when a rule changes, and every match is read again
WAIT = {"commander": 4, "ability": 3}      # turns before not doing it counts as a mistake. Casting other spells first can be right for a while
# What makes the AI's play the likely reason for a loss, set by comparing with 20 games of one deck that were read by hand
MANY, IDLE_ABILITY = 8, 5    # wasted turns altogether, and turns with a key ability left alone
SIGNS = {"block": "Deadly attacks it could have blocked", "idle": "Turns ended with something worth playing",
         "commander": "Turns the commander could be cast", "ability": "Turns a key ability could be used"}
AFTER_COMBAT = {"COMBAT_END", "MAIN2", "END_OF_TURN", "CLEANUP"}
SEARCH = 20_000              # blocks to try before giving up on an answer


# ---------- blocks

def hits(attacker, blockers):
    """The most damage an attacker deals to the player through these blockers."""
    words = attacker.get("keywords") or []
    power = max(0, attacker.get("power") or 0) * (2 if "Double Strike" in words else 1)
    if len(blockers) < (2 if "Menace" in words else 1):
        return power
    if "Trample" not in words:
        return 0
    return max(0, power - sum(1 if "Deathtouch" in words else max(0, (b.get("toughness") or 0) - (b.get("damage") or 0)) for b in blockers))


def deadly(attackers, blocks, me):
    """Whether these blocks ({attacker id: [blockers]}) leave the player dead."""
    total, taken = 0, me.get("commander_damage_taken") or {}
    for a in attackers:
        dealt = hits(a, blocks.get(str(a["id"]), []))
        total += dealt
        if a.get("commander") and dealt and taken.get(a["name"], 0) + dealt >= 21:
            return True
    return total >= me["life"]


def way_out(attackers, blockers, me):
    """Blocks that the player survives, False when there are none, None when there are too many to try."""
    order = sorted(attackers, key=lambda a: -hits(a, []))
    can = {str(a["id"]): [b for b in sorted(blockers, key=lambda b: len(b["can_block"])) if str(a["id"]) in map(str, b["can_block"])] for a in order}
    left = [SEARCH]

    def attempt(n, used, blocks):
        left[0] -= 1
        if not deadly(attackers, blocks, me):
            return blocks
        if n == len(order) or left[0] <= 0:
            return False
        key = str(order[n]["id"])
        free = [b for b in can[key] if b["id"] not in used]
        if "Menace" in (order[n].get("keywords") or []):
            groups = [[a, b] for i, a in enumerate(free) for b in free[i + 1:]]
        else:
            groups = [[b] for b in free]
        if "Trample" in (order[n].get("keywords") or []) and len(free) > 1:
            groups.append(free)
        for group in [*groups, []]:
            found = attempt(n + 1, used | {b["id"] for b in group}, {**blocks, key: group} if group else blocks)
            if found or left[0] <= 0:
                return found
        return False
    found = attempt(0, frozenset(), {})
    return found or (None if left[0] <= 0 else False)


def value(cost):
    """Mana value of a cost like {2}{W}{U/B}. X counts as 0."""
    out = 0
    for part in re.findall(r"\{([^}]+)\}", cost or ""):
        n = re.match(r"\d+", part)
        out += int(n[0]) if n else part != "X"
    return out


def many(lands):
    return f"{lands} land{'' if lands == 1 else 's'}"


def listed(names):
    names = [f"{n} ({names.count(n)})" if names.count(n) > 1 else n for n in dict.fromkeys(names)]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


class Seat:
    """One player's choices, and the signs in them."""

    def __init__(self, n, head, choices, text_of):
        self.name, self.n = head["seats"][n]["name"], n
        self.commanders = head["seats"][n].get("commander") or []
        self.head, self.choices, self.text_of = head, choices, text_of
        self.mine = [(i, c) for i, c in enumerate(choices) if c["seat"] == self.name]
        self.signs, self.count = [], {k: [0, 0] for k in SIGNS}        # checked, unclear
        self.turns = defaultdict(list)          # own turn -> choices of what to play in its main phases, with nothing on the stack
        for _, c in self.mine:
            s = c["state"]
            if c["decision"] == "play" and s.get("active") == self.name and str(s.get("phase")).startswith("MAIN") and not s.get("stack"):
                self.turns[s["turn"]].append(c)

    def me(self, choice):
        return next((p for p in choice["state"]["players"] if p["name"] == self.name), None)

    def sign(self, kind, choice, text, **more):
        self.signs.append({"sign": kind, "turn": choice["state"]["turn"], "step": choice.get("frame"), "choice": choice["n"], "text": text, **more})

    def run(self):
        self.blocks()
        self.idle()
        self.commander()
        self.abilities()
        self.signs.sort(key=lambda s: s["choice"])
        return self

    # ----- the four signs

    def died(self, at):
        """Whether the player was out before the turn of this choice went on after combat. None when the record stops there."""
        turn = self.choices[at]["state"]["turn"]
        for c in self.choices[at + 1:]:
            s = c["state"]
            if s["turn"] > turn or s.get("phase") in AFTER_COMBAT:
                return not any(p["name"] == self.name for p in s["players"])
        return None if not self.head.get("finished") or not self.head.get("winner") else self.head["winner"] != self.name

    def blocks(self):
        for at, c in self.mine:
            if c["decision"] != "block":
                continue
            me, target = self.me(c), f"player:{self.n}"
            attackers = [a for a in c["attackers"] if a.get("attacking") == target]
            if not me or not attackers:
                continue
            by_id, blocks = {str(b["id"]): b for b in c["blockers"]}, defaultdict(list)
            if any("can_block" not in b for b in c["blockers"]):
                self.count["block"][1] += 1
                continue
            for b, a in (c.get("chosen") or {}).items():
                blocks[str(a)].append(by_id.get(str(b), {}))
            if not deadly(attackers, blocks, me):
                continue
            found, died = way_out(attackers, c["blockers"], me), self.died(at)
            if found is None or found and died is None:
                self.count["block"][1] += 1
                continue
            self.count["block"][0] += 1
            if not found or not died:       # nothing would have helped, or something else saved it
                continue
            for a in found:                 # only the blocks it takes
                for b in list(found[a]):
                    fewer = {**found, a: [x for x in found[a] if x is not b]}
                    if not deadly(attackers, fewer, me):
                        found = fewer
            names = {str(a["id"]): a["name"] for a in attackers}
            how = listed([f"{names[a]} with {listed([b['name'] for b in bs])}" for a, bs in found.items() if bs])
            power = sum(hits(a, blocks.get(str(a["id"]), [])) for a in attackers)
            why = f"{power} damage came through at {me['life']} life" if power >= me["life"] else "it took its 21st damage from a commander"
            self.sign("block", c, f"It died to an attack it could have survived: {why}. Blocking {how} was enough.", turns=[c["state"]["turn"]])

    def idle(self):
        starts = sorted(self.turns)
        for turn, following in zip(starts, [*starts[1:], None]):
            c = self.turns[turn][-1]
            if any("forge_would_play" not in o for o in c["options"] if o["id"]):
                self.count["idle"][1] += 1
                continue
            self.count["idle"][0] += 1
            if c["chosen"] != 0:
                continue
            me, hand = self.me(c) or {}, {x["id"]: x for x in c["state"].get("hand") or []}
            later = {o["card_id"] for _, d in self.mine if d["n"] > c["n"] and (following is None or d["state"]["turn"] < following) and (o := self.picked(d))}
            left = [o for o in c["options"] if o["id"] and o["card_id"] not in later]
            spells = list(dict.fromkeys(o["card"] for o in left if o.get("kind") == "spell" and o.get("forge_would_play")
                                        and "Instant" not in (hand.get(o["card_id"], {}).get("type") or "")))      # an instant may wait for a reason
            if spells:
                self.sign("idle", c, f"It ended its turn with {me.get('mana_available') or 0} mana unspent, though Forge's own rules rated {listed(spells)} worth playing.",
                          cards=spells, turns=[turn])
                continue
            # Forge doesn't rate lands. One that is held back only matters while something waits for it
            land = next((o["card"] for o in left if o.get("kind") == "land"), None)
            lands = sum("Land" in x.get("type", "") for x in me.get("battlefield") or [])
            waits = max(hand.values(), key=lambda x: value(x.get("cost")), default={})
            if land and value(waits.get("cost")) > max(lands, me.get("mana_available") or 0):
                self.sign("idle", c, f"It didn't play {land}, with {many(lands)} in play and {waits['name']} in hand, which costs {value(waits['cost'])}.",
                          cards=[land, waits["name"]], turns=[turn])

    @staticmethod
    def picked(c):
        return next((o for o in c["options"] if o["id"] == c["chosen"] and o.get("card_id") is not None), None) if c["decision"] == "play" else None

    def streaks(self, wanted):
        """Runs of own turns in which a play was on offer and never taken: [(the choices that offered it, one for each turn)]. A turn
        without the offer doesn't end a run, because nothing was refused in it; taking the play does."""
        run = []
        for turn in sorted(self.turns):
            offers = [c for c in self.turns[turn] if any(wanted(o) for o in c["options"])]
            if any((o := self.picked(c)) and wanted(o) for c in self.turns[turn]):
                if run:
                    yield run
                run = []
            elif offers:
                run.append(offers[-1])
        if run:
            yield run

    def commander(self):
        for name in self.commanders:
            def cast(o):
                return o.get("kind") == "spell" and o.get("card") == name
            for run in self.streaks(cast):
                self.count["commander"][0] += len(run)
                if len(run) >= WAIT["commander"]:
                    spare = sum(c["chosen"] == 0 for c in run)
                    self.sign("commander", run[-1], f"{name} could be cast on {len(run)} turns, {span(run)}, and wasn't."
                              + (f" On {spare} of them it ended the turn with the mana for it unspent." if spare else ""), cards=[name], turns=turns_of(run))

    def abilities(self):
        """Station, which switches a card on, and the commander's own abilities. Others are too often better left alone."""
        found = dict.fromkeys((o["card_id"], o["card"], o["text"]) for turn in self.turns.values() for c in turn for o in c["options"] if o.get("kind") == "ability")
        for card_id, card, text in found:
            station = text.strip().startswith("Station")
            if not station and card not in self.commanders:
                continue
            if not station and (":" not in text or re.search(r"sacrifice|discard|pay|exile|remove", text.split(":")[0], re.I)):     # may cost more than it gives
                self.count["ability"][1] += 1
                continue
            full = self.full(card) if station else None

            def use(o):
                return o.get("kind") == "ability" and o.get("card_id") == card_id and o.get("text") == text
            for run in self.streaks(use):
                if station and full is None:
                    self.count["ability"][1] += len(run)
                    continue
                if station:
                    run = [c for c in run if self.charge(c, card_id) < full and self.crew(c, card_id)]
                self.count["ability"][0] += len(run)
                if len(run) >= WAIT["ability"]:
                    what = (f"{card} could be charged with Station on {len(run)} turns, {span(run)}, and wasn't, with creatures free to tap." if station else
                            f"{card} had an ability it could pay for on {len(run)} turns, {span(run)}, and never used it: {text.strip().splitlines()[0][:140]}")
                    self.sign("ability", run[-1], what, cards=[card], turns=turns_of(run))

    def crew(self, choice, card_id):
        """Whether an untapped creature could have added a charge."""
        return any("Creature" in x.get("type", "") and not x.get("tapped") and (x.get("power") or 0) > 0 and x["id"] != card_id
                   for x in (self.me(choice) or {}).get("battlefield") or [])

    def full(self, card):
        """The charge counters after which Station does nothing more, or None when the card's text isn't known."""
        steps = re.findall(r"(\d+)\+ \|", self.text_of(card) or "")
        return max(map(int, steps)) if steps else None

    def charge(self, choice, card_id):
        card = next((x for p in choice["state"]["players"] for x in p.get("battlefield") or [] if x["id"] == card_id), {})
        return next((n for k, n in (card.get("counters") or {}).items() if k.lower() == "charge"), 0)


def turns_of(run):
    return [c["state"]["turn"] for c in run]


def span(run):
    return f"from turn {run[0]['state']['turn']} to {run[-1]['state']['turn']}"


def level(signs, lost):
    """2: the AI's play probably cost it the match. 1: it made mistakes that may not have decided it. 0: no sign of a mistake."""
    if not signs:
        return 0
    wasted = {k: {t for s in signs if s["sign"] == k for t in s["turns"]} for k in WAIT.keys() | {"idle"}}
    heavy = any(s["sign"] == "block" for s in signs) or len(wasted["ability"]) >= IDLE_ABILITY or sum(map(len, wasted.values())) >= MANY
    return 2 if lost and heavy else 1


def read(record, text_of=lambda card: None):
    """What the choices of a Forge match say about how each seat was played: one dict for each seat. Nothing for games of older
    engines, whose records don't name the replay frame of a choice: they also hold plays that a look-ahead AI only imagined."""
    head, *choices = record
    choices = [c for c in choices if c.get("type") == "choice"]
    if not any("frame" in c for c in choices):
        return []
    out = []
    for n, s in enumerate(head["seats"]):
        seat = Seat(n, head, choices, text_of).run()
        lost = bool(head.get("finished") and head.get("winner") and head["winner"] != s["name"])
        out.append({"seat": n, "level": level(seat.signs, lost), "signs": seat.signs,
                    "checks": [{"sign": SIGNS[k], "checked": a, "unclear": b} for k, (a, b) in seat.count.items()]})
    return out
