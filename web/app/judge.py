"""The judge of a finished match: plain code that checks the plays against the rules, without any AI.

Forge and XMage enforce the rules while they play, so a finished game of theirs is legal and scores 0. A game written down
from a video can hold mistakes, of the players or of the transcript. The checks here only speak up when the record proves
that something can't be right, so whatever could explain a play makes that play "not checked" instead of wrong.

Score: 0 good, 1 simple mistake, 2 the match is invalid. No score when nothing could be checked.
"""
import json
import logging
import math
import re
import threading
import time
from datetime import date, timedelta
from collections import Counter, defaultdict

from fastapi import APIRouter, HTTPException

from . import decks as dk

log = logging.getLogger("judge")

RULES = "rules 2"       # kept with each score. A new number makes the app judge every match again
ENGINES = {"forge": "Forge", "mage": "XMage"}
CHECKS = {              # what is checked, in the order it is shown
    "land": "One land per turn",
    "timing": "Lands, attacks and spells at the right time",
    "mana": "Enough mana for the spells",
    "attack": "Attackers that were able to attack",
    "out": "Nobody plays on after losing",
    "deck": "Cards allowed in the deck",
}
UNSEEN = ["Targets", "Colors of mana, and what was tapped", "Triggers and effects", "Blocks and combat damage", "Whether a card really was in hand"]

EXTRA_LAND = re.compile(r"additional lands?\b|any number of lands|play lands? from|lands? .{0,40}as though", re.I)
FREE_CAST = re.compile(r"without paying|you may (?:cast|play)|may (?:cast|play) (?:it|that|them|this|one|any)|cast (?:it|that card|them|the copy)|cascade|discover|suspend", re.I)
CHEAPER = re.compile(r"\bless\b|rather than pay|without paying|convoke|improvise|delve|affinity|emerge|undaunted|assist|escape|flashback|miracle|madness|"
                     r"morph|disguise|offering|for \{0\}", re.I)
OTHER_COST = re.compile(r"^(?!(?:Equip|Cycling|\w+cycling|Kicker|Multikicker|Crew|Ward|Echo|Fortify|Reconfigure|Unearth|Embalm|Eternalize|Level up|Buyback|"
                        r"Replicate|Entwine|Adapt|Monstrosity|Outlast|Scavenge|Encore|Cumulative upkeep|Transfigure|Transmute|Forecast|Reinforce)\b)"
                        r"[A-Z][\w']*(?: [\w']+){0,2}(?: |—)\{", re.M)
ENDLESS = re.compile(r"for each|equal to|amount|that much|twice|double|additional|\{X\}|untap|X mana|among", re.I)
SNEAKY = re.compile(r"\bhaste\b|\battacking\b|ninjutsu", re.I)
SURVIVES = re.compile(r"can't lose|don't lose|doesn't lose|life total can't|instead of losing|would lose the game", re.I)
FOR_ALL = re.compile(r"\b(?:each|any|all|another|other|target|that|chosen) (?:player|opponent|creature|spell|land)|\bplayers\b|\bopponents? (?:may|can)|"
                     r"^(?:Creatures|Spells|\w+ (?:creatures|spells)) (?:have|cost)", re.I | re.M)
MANA_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}


# When cards were banned in Commander since YouTube shows games of it. A card that is banned today may have been legal in the video.
BANNED = {"Prophet of Kruphix": "2016-01-18", "Leovold, Emissary of Trest": "2017-04-24", "Iona, Shield of Emeria": "2019-07-08", "Paradox Engine": "2019-07-08",
          "Flash": "2020-04-20", "Hullbreacher": "2021-07-12", "Golos, Tireless Pilgrim": "2021-09-13", "Primeval Titan": "2012-09-20", "Sundering Titan": "2012-06-20",
          "Dockside Extortionist": "2024-09-23", "Jeweled Lotus": "2024-09-23", "Mana Crypt": "2024-09-23", "Nadu, Winged Wisdom": "2024-09-23"}
LATER = timedelta(days=180)      # a video can come out long after the game


class Unknown(Exception):
    """The record doesn't settle this play."""


def makes(info):
    """The most mana one use of this card can give, or Unknown when it has no fixed limit."""
    text = info.get("text") or ""
    if "Land" in info["type_line"] and "Basic" in info["type_line"]:
        return 1
    if not re.search(r"\badds?\b.*(?:\{|mana)", text, re.I):
        return 1 if "Land" in info["type_line"] else 0
    if ENDLESS.search(text):
        raise Unknown
    most = 1
    for part in re.findall(r"\badds? ([^.\n]*)", text, re.I):
        words = [n for w, n in MANA_WORDS.items() if re.search(rf"\b{w}\b", part, re.I)]
        most = max(most, *(len(re.findall(r"\{[WUBRGC]\}", option)) for option in re.split(r",? or ", part)), *words, 1)
    return most


class Seat:
    """What the record says about one player so far."""
    def __init__(self):
        self.field, self.before = Counter(), Counter()     # cards on the battlefield now, and when the turn began
        self.recent = Counter()                             # cards that arrived or were used this turn
        self.used = set()                                   # every card this player has shown
        self.casts, self.spent, self.lands = Counter(), 0, 0
        self.doubt = False      # something they did this turn is not certain, so what follows from it isn't either
        self.life = None
        self.gone = None        # the turn after which this player was out


class Case:
    """One video game, checked play by play."""

    def __init__(self, game, know):
        self.game, self.know = game, know
        self.names = [d["player"] for d in game["tags"]["decks"]]
        self.commanders = {d["player"]: d["commander"] for d in game["tags"]["decks"]}
        self.seats = {n: Seat() for n in self.names}
        self.count = {k: [0, 0] for k in CHECKS}            # rule -> [checked, not checked]
        self.errors = []
        for out in game.get("eliminated") or []:
            if out["seat"] in self.seats:
                self.seats[out["seat"]].gone = out["turn"]
        self.last = {n: max((p["turn"] for p in game["plays"] if p["seat"] == n), default=0) for n in self.names}
        self.mixed = set()          # turns in which more than one player seems to have their turn
        self.turn_of = self.owners()

    def owners(self):
        """Whose turn each turn is: lands and attacks only happen in one's own turn. None when the plays disagree or say nothing."""
        seen = defaultdict(Counter)
        for p in self.game["plays"]:
            if p["seat"] in self.seats and p["action"] in ("land", "attack") and certain(p):
                seen[p["turn"]][p["seat"]] += 1
        # turns should count every player's turn, but when several players act in most of them, they count rounds
        shared = sum(len(s) > 1 for s in seen.values())
        self.rounds = shared > 2 and shared * 4 > len(seen)
        if self.rounds:
            return {}
        first = {}
        for p in self.game["plays"]:
            first.setdefault(p["turn"], p["seat"])
        out = {}
        for turn, seats in seen.items():
            if len(seats) == 1:
                out[turn] = next(iter(seats))
            elif first.get(turn) in seats:
                out[turn] = first[turn]
                self.mixed.add(turn)
        return out

    # ----- helpers

    def fact(self, name):
        info = self.know(name)
        if not info:
            raise Unknown
        return info

    def texts(self, seat):
        """The texts that could change the rules for a player: of the cards they have shown, and the lines of
        others' cards that work for everybody. Raises Unknown when one can't be read."""
        out = []
        for who, s in self.seats.items():
            for n in s.used | set(self.commanders[who]):
                text = "" if n.endswith(" Token") else self.fact(n)["text"] or ""
                out += [text] if who == seat else [line for line in text.split("\n") if FOR_ALL.search(line)]
        return out

    def turns(self, turn):
        """The most turns one player can have had. Turns come around faster once others are out, and who acts no more may be out."""
        if self.rounds:
            return turn + 1
        ends = [min(self.last[n], s.gone or self.last[n]) for n, s in self.seats.items()]
        return math.ceil(sum(1 / max(1, sum(e >= t for e in ends)) for t in range(1, turn + 1))) + 1

    def rule(self, key, check, play, k):
        """Runs one check. It returns None when all is well, or (severity, card, title, why)."""
        try:
            found = check(play)
        except Unknown:
            self.count[key][1] += 1
            return
        self.count[key][0] += 1
        if found:
            severity, card, title, why = found
            self.errors.append({"play": k, "player": play["seat"], "severity": severity, "card": card, "title": title, "why": why,
                                "sure": certain(play) and not self.seats[play["seat"]].doubt, "rule": CHECKS[key]})

    # ----- the rules

    def land(self, p):
        s = self.seats[p["seat"]]
        s.lands += 1
        if s.lands == 1:
            return None
        if any(EXTRA_LAND.search(t) for t in self.texts(p["seat"])):
            raise Unknown
        return (1, card(p), f"{p['seat']} plays land number {s.lands} this turn",
                "A player may play one land each turn, and none of the cards they have shown allows another.")

    def timing(self, p):
        owner = self.turn_of.get(p["turn"])
        if owner is None:
            raise Unknown
        if owner == p["seat"]:
            return None
        if p["action"] in ("land", "attack"):
            if any(re.search(r"additional combat|extra turn|any time|flash|onto the battlefield", t, re.I) for t in self.texts(p["seat"])):
                raise Unknown
            what = "plays a land" if p["action"] == "land" else "attacks"
            return 1, card(p), f"{p['seat']} {what} in {owner}'s turn", "Lands are played and attacks are made only in one's own turn."
        if p["turn"] in self.mixed:     # the turn number may be the mistake, and the land or attack tells it already
            raise Unknown
        for name in p["cards"][:1]:
            info = self.fact(name)
            if "Instant" in info["type_line"] or re.search(r"\bflash\b", info["text"] or "", re.I):
                return None
            if any(re.search(r"\bflash\b", t, re.I) or FREE_CAST.search(t) for t in [info["text"] or "", *self.texts(p["seat"])]):
                raise Unknown
            return (1, name, f"{p['seat']} casts {name} in {owner}'s turn",
                    f"{name} is not an instant and has no flash, and none of the cards {p['seat']} has shown lets it be cast then.")
        raise Unknown

    def mana(self, p):
        s, total = self.seats[p["seat"]], 0
        if len(p["cards"]) != 1 or " // " in p["cards"][0]:
            raise Unknown
        name = p["cards"][0]
        info = self.fact(name)
        if " // " in info["name"]:
            raise Unknown
        start = next((c["from"] for c in p.get("changes") or [] if c["card"] == name), "hand")
        text = info["text"] or ""
        tax = 2 * s.casts[name] if start == "command" else 0
        if start == "command" and certain(p):
            s.casts[name] += 1
        if start not in ("hand", "command") or CHEAPER.search(text) or OTHER_COST.search(text):
            raise Unknown
        if any(CHEAPER.search(t) or FREE_CAST.search(t) or "extra turn" in t for t in self.texts(p["seat"])):
            raise Unknown
        s.spent += info["cmc"] + tax
        lands = 0
        for n, k in (s.before | s.recent).items():
            if n.endswith(" Token"):
                total += k              # a Treasure, at most
                continue
            i = self.fact(n)
            total += k * makes(i)
            lands += k * ("Land" in i["type_line"])
        # lands nobody mentioned: at most one for each turn this player can have had
        total += max(0, self.turns(p["turn"]) - lands)
        if s.spent <= total:
            return None
        return (2, name, f"{p['seat']} can't have had the mana for {name}",
                f"The spells they cast this turn cost at least {s.spent:g} mana" + (f", with {tax} of commander tax" if tax else "")
                + f". Their lands and other sources give {total} at most, even with a land played every turn.")

    def attack(self, p):
        s, texts = self.seats[p["seat"]], None
        for name in p["cards"]:
            if name.endswith(" Token"):
                continue
            info = self.fact(name)
            if re.search(r"^Defender\b", info["text"] or "", re.M):
                if any(re.search("defender", t, re.I) for t in self.texts(p["seat"]) if t != info["text"]) or "as though" in info["text"]:
                    raise Unknown
                return 1, name, f"{name} attacks although it has defender", "A creature with defender can't attack."
            if s.before[name] or not s.recent[name] or "Creature" not in info["type_line"]:
                continue
            texts = texts if texts is not None else self.texts(p["seat"])
            if any(SNEAKY.search(t) for t in texts):
                raise Unknown
            return (1, name, f"{name} attacks in the turn it came into play",
                    "A creature can't attack in the turn it comes under a player's control unless it has haste, and none of the cards they have shown gives it haste.")
        return None

    def out(self, p):
        s = self.seats[p["seat"]]
        if s.gone is not None and p["turn"] > s.gone:
            return 2, card(p), f"{p['seat']} still plays after being out", f"The record has them out of the game in turn {s.gone}, and they act in turn {p['turn']}."
        if s.life is not None and s.life[0] <= 0 and p["turn"] > s.life[1]:
            if any(SURVIVES.search(t) for t in self.texts(p["seat"])):
                raise Unknown
            return (2, card(p), f"{p['seat']} still plays at {s.life[0]} life",
                    f"A player with 0 or less life loses the game. They were at {s.life[0]} in turn {s.life[1]}.")
        return None

    def deck(self, p):
        identity = set()
        if not self.commanders[p["seat"]]:
            raise Unknown
        for c in self.commanders[p["seat"]]:
            identity |= set(self.fact(c)["colors"])
        for name in p["cards"][:1]:
            info = self.fact(name)
            wrong = set(info["colors"]) - identity
            if not wrong and not info["legal"] and (self.was_legal(info["name"]) or self.agreed(info["name"])):
                raise Unknown
            if not wrong and info["legal"]:
                return None
            # it may be someone else's card
            if any(name in o.used for n, o in self.seats.items() if n != p["seat"]) or any(
                    re.search(r"(?:opponent|player|owner|exiled|each library).*\b(?:cast|play)|\b(?:cast|play)\b.*(?:opponent|exiled|own)|gain control|copy", t, re.I | re.S)
                    for t in self.texts(p["seat"])):
                raise Unknown
            if wrong:
                return (2, name, f"{name} doesn't belong in {p['seat']}'s deck",
                        f"Its color identity goes beyond that of {' and '.join(self.commanders[p['seat']])}.")
            return 2, name, f"{name} is not legal in Commander", "The card is banned, or not allowed in the format."
        raise Unknown

    def agreed(self, name):
        """Whether it is a commander in this game. Everybody sees those before the start, so the table allowed it, such as one from a joke set."""
        return any((self.know(c) or {}).get("name") == name for theirs in self.commanders.values() for c in theirs)

    def was_legal(self, name):
        """Whether a card that is banned today may have been legal when this game was played."""
        since, shown = BANNED.get(name), (self.game["tags"].get("source") or {}).get("published")
        return bool(since) and (not shown or date.fromisoformat(shown[:10]) < date.fromisoformat(since) + LATER)

    # ----- the whole game

    def follow(self, p):
        """Moves the cards as the record says."""
        s = self.seats[p["seat"]]
        s.doubt = s.doubt or not certain(p)
        s.used.update(p["cards"])
        s.recent.update(c for c in p["cards"] if p["action"] == "cast")
        for c in p.get("changes") or []:
            owner = c["seat"] if c["seat"] in self.seats else None
            side = c.get("controller") if c.get("controller") in self.seats else owner
            if not owner or not c["card"]:
                continue
            n, name = max(1, min(int(c.get("count") or 1), 40)), c["card"] + (" Token" if c.get("token") and not c["card"].endswith(" Token") else "")
            if c["from"] == "battlefield":
                holder = next((x for x in (side, owner, *self.names) if self.seats[x].field[name] > 0), None)
                if holder:
                    self.seats[holder].field[name] = max(0, self.seats[holder].field[name] - n)
                    self.seats[holder].field += Counter()
            if c["to"] == "battlefield":
                self.seats[side].field[name] += n
                if name not in p["cards"] or p["action"] != "cast":
                    self.seats[side].recent[name] += n
            if not c.get("token"):
                self.seats[owner].used.add(c["card"])
                self.seats[side].used.add(c["card"])
        for x in p.get("life") or []:
            if x["seat"] in self.seats and certain(p):
                self.seats[x["seat"]].life = (x["life"], p["turn"])

    def run(self):
        turn = None
        for k, p in enumerate(self.game["plays"]):
            if p["turn"] != turn:
                turn = p["turn"]
                for s in self.seats.values():
                    s.before, s.recent, s.spent, s.lands, s.doubt = Counter(s.field), Counter(), 0, 0, False
            if p["seat"] not in self.seats:
                continue
            does = p["action"]
            # the cards of this play count from here on, except for what they would have to pay for themselves
            self.rule("out", self.out, p, k)
            if does == "land":
                self.rule("land", self.land, p, k)
            if does in ("land", "attack", "cast"):
                self.rule("timing", self.timing, p, k)
            if does == "cast":
                self.rule("mana", self.mana, p, k)
            if does in ("land", "cast"):
                self.rule("deck", self.deck, p, k)
            if does == "attack":
                self.rule("attack", self.attack, p, k)
            self.follow(p)
        return self


def certain(play):
    """Whether the transcript left no doubt about this play."""
    return bool(play.get("sure", True)) and not play.get("issues")


def card(play):
    return play["cards"][0] if play["cards"] else ""


def card_names(game):
    names = {c for d in game["tags"]["decks"] for c in d["commander"]} | {c for p in game["plays"] for c in p["cards"]}
    names |= {c["card"] for p in game["plays"] for c in p.get("changes") or [] if not c.get("token")}
    return sorted(n for n in names if n and not n.endswith(" Token"))


def judge_video(game, know):
    """The verdict on a game from a video. `know` gives the facts of a card by name, or None."""
    case = Case(game, know).run()
    checked = sum(n for n, _ in case.count.values())
    return {"score": max((e["severity"] for e in case.errors if e["sure"]), default=0) if checked else None, "errors": case.errors,
            "checks": [{"rule": CHECKS[k], "checked": n, "skipped": m} for k, (n, m) in case.count.items()], "unseen": UNSEEN}


TOUCHES = re.compile(r"target|destroy|exile|remov|counter|kill|sacrific|equip|enchant|block|tap|bounce|return|steal|cop(?:y|ies)|damage", re.I)
LIFE = re.compile(r"damage|life|drain|los[et]|pay|gain|hits?\b|poison|attack", re.I)
ELSEWHERE = re.compile(r"cycling|channel|bloodrush|ninjutsu|reinforce|forecast|transmute|from (?:your|a|their) (?:hand|graveyard)|in your (?:hand|graveyard)|discard this|exile this card from", re.I)


def gaps(game, know=lambda name: None, listed=()):
    """Signs that a play was left out when a video was written down. They are questions for whoever did that, never errors of the
    players, so they don't count in the score. `listed` are the names in the decklists. [{"play": index or None, "text": ...}]"""
    names, plays, out = [d["player"] for d in game["tags"]["decks"]], game["plays"], []
    arrived, seen, buried = set(), set(), set()       # cards that were on the battlefield, anywhere, in a graveyard
    nameless = set()                                  # (owner, zone) where cards went that nobody named
    life = {}                                         # seat -> (life, whether something since could have changed it)
    listed = sorted({n for n in listed if len(n) > 7 or " " in n}, key=len, reverse=True)

    def ask(k, text): out.append({"play": k, "text": text})

    for k, p in enumerate(plays):
        moves = [c for c in p.get("changes") or [] if not c.get("token")]
        moved = {c["card"] for c in moves}
        if certain(p):
            for name in p["cards"]:
                if name in arrived or name.endswith(" Token") or p["action"] not in ("attack", "block", "ability"): continue
                if p["action"] == "ability" and (name in seen or name in moved or ELSEWHERE.search((know(name) or {}).get("text") or "")): continue
                does = {"attack": "attacks with", "block": "blocks with", "ability": "uses"}[p["action"]]
                ask(k, f"{p['seat']} {does} {name}, but no earlier play cast it or put it on the battlefield.")
                arrived.add(name)       # asking once is enough
            for c in moves:
                name, lost = c["card"], (c["seat"], c["from"]) in nameless
                if not name or lost: continue
                if c["from"] == "battlefield" and name not in arrived:
                    ask(k, f"{name} leaves the battlefield, but no earlier play cast it or put it there.")
                elif c["from"] == "graveyard" and name not in buried | arrived:
                    ask(k, f"{name} comes from a graveyard, but no earlier play put it there.")
            text = p.get("text") or ""
            if TOUCHES.search(text):
                for name in listed:
                    if name in text:
                        text = text.replace(name, " ")
                        if name not in seen | moved | set(p["cards"]):
                            ask(k, f"This play involves {name}, but no earlier play cast it or put it on the battlefield.")
                            seen.add(name)
        cause = p["action"] == "attack" or LIFE.search(p.get("text") or "")
        life = {s: (n, c or bool(cause)) for s, (n, c) in life.items()}
        for x in p.get("life") or []:
            before = life.get(x["seat"])
            if before and before[0] != x["life"] and not before[1]:
                ask(k, f"{x['seat']} goes from {before[0]} to {x['life']} life, but no play since then explains it.")
            life[x["seat"]] = (x["life"], False)
        for c in moves:
            if not c["card"]: nameless.add((c["seat"], c["to"]))
            elif c["to"] == "battlefield": arrived.add(c["card"])
            elif c["to"] == "graveyard": buried.add(c["card"])
        seen |= moved | set(p["cards"])

    turns = sorted({p["turn"] for p in plays})
    for a, b in zip(turns, turns[1:]):
        if b - a > 1: ask(None, f"There is no play in turn {a + 1}." if b - a == 2 else f"There is no play in turns {a + 1} to {b - 1}.")
    case = Case(game, know)
    if case.rounds:
        ask(None, "In many turns several players play lands or attack. A turn belongs to one player: count every player's turn.")
        return out
    ends = {e["seat"]: e["turn"] for e in game.get("eliminated") or []}
    out += skipped_turns(case.turn_of, ends, any("extra turn" in ((know(n) or {}).get("text") or "") for n in seen))
    for n in names:
        acts = sorted({p["turn"] for p in plays if p["seat"] == n})
        for a, b in zip([0, *acts], [*acts, ends.get(n, turns[-1] if turns else 0)]):
            if b - a > 3 * len(names): ask(None, f"{n} does nothing between turn {a} and turn {b}.")
    return out


def skipped_turns(owner, ends, extra):
    """Turns that break the order the players sit in. The order is what most neighboring turns show."""
    after = defaultdict(Counter)
    for t, who in owner.items():
        if owner.get(t + 1): after[who][owner[t + 1]] += 1
    out = []
    for t, who in sorted(owner.items()):
        then = owner.get(t + 1)
        if not then: continue
        (usual, n), *others = after[who].most_common(2)
        if usual == then or n < 2 or others[0][1] * 2 > n or ends.get(usual, t + 1) <= t or then == who and extra: continue
        out.append({"play": None, "text": f"Turn {t} is {who}'s and turn {t + 1} is {then}'s, but {usual} usually comes after {who}. "
                                          f"A turn of {usual} may be missing, unless a turn was skipped or extra."})
    return out


class Judge:
    """Judges every match by itself, a moment after it appears, and again when it or the rules here change."""

    def __init__(self, db, matches):
        self.db, self.matches = db, matches
        self.lock, self.asked = threading.Lock(), {}
        with db.lock:           # scores that an AI gave, before there were rules here, are kept apart
            db.run("CREATE TABLE IF NOT EXISTS judgements_ai AS SELECT * FROM judgements WHERE 0")
            db.run("INSERT INTO judgements_ai SELECT * FROM judgements WHERE model NOT LIKE 'rules %'")
            db.run("DELETE FROM judgements WHERE model NOT LIKE 'rules %'")

    def verdict(self, match_id, look_up=True):
        """The verdict on one match, or None when there is no such match."""
        source = match_id.partition(":")[0]
        if source in ENGINES:
            return {"score": 0, "errors": [], "engine": ENGINES[source]}
        game = self.matches.record(match_id)
        if not game:
            return None
        names = card_names(game)
        facts = {n: self.db.card(n) for n in names}
        missing = [n for n, i in facts.items() if not i and n not in self.asked.setdefault(match_id, set())]
        if missing and look_up:
            self.matches.look_up(missing)
            facts.update({n: self.db.card(n) for n in missing})
            self.asked[match_id].update(missing)
        return judge_video(game, facts.get)

    def judge(self, match_id):
        """Judges a match and keeps the score."""
        with self.lock:
            now = time.time()       # before reading, so a match that changes meanwhile is judged again
            v = self.verdict(match_id)
            if v and v["score"] is not None:
                self.db.run("INSERT OR REPLACE INTO judgements(match_id,stamp,score,model,created,review) VALUES(?,?,?,?,?,?)",
                            match_id, RULES, v["score"], RULES, now, json.dumps({k: x for k, x in v.items() if k != "score"}))
            else:
                self.db.run("DELETE FROM judgements WHERE match_id=?", match_id)
            return v

    def sweep(self):
        """Judges what has no current score."""
        for row in self.matches.rows():
            if self.matches.score(row["id"], RULES) is None:
                try:
                    self.judge(row["id"])
                except dk.DeckError as e:
                    log.warning("the judge waits for the card service: %s", e)
                    return
                except Exception:
                    log.exception("judging %s failed", row["id"])

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                self.sweep()
            except Exception:
                log.exception("the judge failed")
            time.sleep(60)


def routes(judge):
    router = APIRouter(prefix="/api/matches/{match_id}/judge")

    @router.get("")
    def view(match_id: str):
        try:
            if not judge.matches.exists(match_id):
                raise HTTPException(404, "Not found")
            verdict = judge.judge(match_id)
        except dk.DeckError:            # the card service is away: judge with the cards the app knows
            verdict = judge.verdict(match_id, look_up=False)
        except (ValueError, KeyError, TypeError, AttributeError, OSError):
            log.exception("match %s", match_id)
            raise HTTPException(422, "This match can't be read") from None
        return verdict
    return router
