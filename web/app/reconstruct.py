"""Rebuilds a game from a video that did not pass, with more care than the first reading.

A model that has to write down a whole game in one answer leaves much out, and a weak one nearly everything. So here it reads the
transcript in parts. For each part it gets the table as it stands by then, worked out from the plays so far, and returns the plays of
that part alone. Then the judge and Forge's rules engine say what still doesn't fit, and the model goes through that with the whole
transcript, as in corrections.py. Only here it may also add a play that nobody mentions but that must have happened.

Such plays stay recognizable. `basis` is missing when a play was heard: words of the transcript prove it. It is "unproven" when the words
the model gave are not in the transcript, and "deduced" when it only follows from other plays. Both are never `sure`.
"""
import json
import math
import re

from . import corrections, judge, rebuild
from .matches import summary

SIZE, MOST = 36_000, 4      # characters of a part, and how many parts at most. Every part is a request, and free models allow few a day. A good first reading writes down up to 170 plays in one answer; a part has 50 to 70
FORMER = (18_000, 8)        # until 2026-12-25. Games that were begun then go on with it
BEFORE = 1_500              # characters before a part that are shown with it
THIN = 0.4                  # plays per 1,000 characters. Good readings of real videos had 1.5 to 2, nearly empty ones under 0.25
MOST_UNSURE = 1 / 3         # of the plays. With more, the game is a guess
ROUNDS = 2
BASIC = {"Plains", "Island", "Swamp", "Mountain", "Forest", "Wastes"}
MOST_IMPOSSIBLE = 0.1       # of the plays that Forge can't play. 9 games that passed until 2026-12-25 had 0 to 9%, and 9 of 12 copies with a third of the casts removed, or a fifth of the plays given to another player, had more
NOTES = 12                  # how many of those are kept with the game
ENDED = "game ended before it"           # Forge's game was over by then, which says nothing about the play
IMPOSSIBLE = re.compile(r"is missing from the list|something that is not in the list must have|was not on the table in|was not in the rebuilt game any more|had already lost")
MISSING = re.compile(r"without paying mana|is missing from the list|was not (?:on the table|there)|came into play in the rebuilt|was not on the battlefield")

PROMPT = """This video was read before, and that reading was not good enough. So now you read its transcript in parts, with care. \
Above are the rules for writing down plays; they hold here too, except that you write down only the part in <part>, and that the game \
goes on from <table>.

- Go through the part line by line. Write down every land, spell, ability, attack, block and elimination that the players say they do, \
also the small ones. A part of a game usually holds 40 to 70 plays. Don't summarize, and don't merge several plays into one.
- <table> is what the plays so far lead to. Lands and small cards may be missing from it. <last> holds the last plays, and <before> the \
end of the previous part, whose plays are already written down: don't repeat them. A play that begins there and ends in <part> does belong to <part>.
- turn goes on counting from the turn in <last>. Every player's turn is one turn, and the players take them in the order given.
- <earlier> is the first reading. It leaves out much and has mistakes. Use it to recognize names, never as proof. \
<wrong> says what did not fit in it: look with special care where this part is about that.
- evidence: 5 to 20 words copied exactly from <part> that show the play, with their spelling mistakes.
- game says where this part stands: "none" when no Commander game is played in this video, "before" when the game hasn't begun by the end \
of the part, "playing", or "over" when it ends in this part. Leave out what is played after the first game.
- players: everybody in the game with their commander, but only while <players> is empty or has mistakes. Otherwise leave it empty.
- winner, and eliminated for players who go out in this part: only with evidence. Otherwise leave them empty."""

AGAIN = """
Your first answer for this part had only {n} plays, which is very few for its length. Read it again line by line and give all plays."""


def schema(game_schema):
    p, text, number = game_schema["properties"], {"type": "string"}, {"type": "integer"}
    def obj(**props): return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
    return obj(game={"type": "string", "enum": ["none", "before", "playing", "over"]}, players=p["players"],
               plays={"type": "array", "items": obj(evidence=text, **p["plays"]["items"]["properties"])}, winner=text, winner_evidence=text,
               eliminated={"type": "array", "items": obj(seat=text, turn=number, evidence=text)})


def split(text, size=None, most=None):
    """[(the end of what came before, the part)], cut between words."""
    n = min(most or MOST, max(1, math.ceil(len(text) / (size or SIZE))))
    cuts = [0]
    for i in range(1, n):
        at = len(text) * i // n
        line, word = text.find("\n", at, at + 600), text.find(" ", at, at + 600)
        cuts.append(line + 1 if line >= 0 else word + 1 if word >= 0 else at)
    cuts.append(len(text))
    return [(text[max(0, a - BEFORE):a], text[a:b]) for a, b in zip(cuts, cuts[1:])]


# ---------- the parts

def as_record(game):
    return {"tags": {"decks": [{"player": p["name"], "commander": p["commander"]} for p in game["players"]]},
            "plays": game["plays"], "eliminated": game["eliminated"], "turns": game["turns"], "winner": game["winner"]}


def table(game, know):
    """What everybody has on the battlefield after these plays, in words."""
    case = judge.Case(as_record(game), know)
    for p in game["plays"]:
        if p["seat"] in case.seats: case.follow(p)
    out = []
    for name, s in case.seats.items():
        cards = ", ".join(f"{n} {c}" if n > 1 else c for c, n in sorted((c, n) for c, n in s.field.items() if n > 0))
        out.append(f"{name}: " + ("out of the game" if s.gone else f"{s.life[0] if s.life else 'unknown'} life; battlefield: {cards or 'nothing known'}"))
    return "\n".join(out)


def order(game, know):
    turns = [t["seat"] for t in rebuild.into_turns(as_record(game), [p["name"] for p in game["players"]], know) if t["seat"]]
    return rebuild.seating(turns, [p["name"] for p in game["players"]])


def brief(plays):
    return "\n".join(f"turn {p['turn']} {p['seat']} {p['action']} {', '.join(p['cards'])}: {p['text']}" for p in plays)


def request(question, game, first, before, part, know, wrong=(), few=None):
    """`question` has the rules, the title and the decklists, without the transcript."""
    names = [{"name": p["name"], "commander": p["commander"]} for p in game["players"]]
    seats = order(game if len(game["plays"]) > 8 or not first else first, know) if names else []
    return (f"{question}\n\n<players>{json.dumps(names, ensure_ascii=False) if names else ''}</players>\n<order>{', then '.join(seats)}</order>\n"
            f"<earlier>\n{brief(first['plays']) if first else ''}\n</earlier>\n<wrong>\n{chr(10).join('- ' + w for w in wrong[:25])}\n</wrong>\n<table>\n{table(game, know) if game['plays'] else 'The game has not begun.'}\n</table>\n"
            f"<last>\n{brief(game['plays'][-8:])}\n</last>\n<before>\n{before}\n</before>\n<part>\n{part}\n</part>\n\n{PROMPT}" + (AGAIN.format(n=few) if few is not None else ""))


def few(answer, part):
    """How many plays an answer has, when that is suspiciously few, or None."""
    n = len(answer["plays"])
    return n if answer["game"] in ("playing", "over") and n < THIN * len(part) / 1000 else None


def join(game, answer, heard):
    """Adds the plays of a part to the game. `heard` holds the words that can prove them."""
    if answer["players"] and not game["plays"]: game["players"] = answer["players"]
    names, plays = [p["name"] for p in game["players"]], game["plays"]
    given = [p for p in answer["plays"] if p["seat"] in names]
    last = plays[-1] if plays else None
    if last and given and given[0]["turn"] <= 2 < last["turn"]:       # it began to count anew
        more = last["turn"] - given[0]["turn"] + (given[0]["seat"] != last["seat"])
        for p in given: p["turn"] += more
        for e in answer["eliminated"]: e["turn"] += more
    known = plays[-8:]
    for p in given:
        if any(corrections.same(p, x) for x in known): continue
        proof = p.pop("evidence")
        if not heard.says(proof): p.update(sure=False, basis="unproven")
        plays.append(p)
    if answer["winner"] in names and heard.says(answer["winner_evidence"]): game["winner"] = answer["winner"]
    for e in answer["eliminated"]:
        if e["seat"] in names and heard.says(e["evidence"]):
            game["eliminated"] = [x for x in game["eliminated"] if x["seat"] != e["seat"]] + [{"seat": e["seat"], "turn": e["turn"]}]
    game["turns"] = max([0, *(p["turn"] for p in plays)])


def begin(first):
    """The game before any part is read. Who plays, who wins and who goes out is taken from the first reading, until a part says otherwise."""
    return {"is_commander_game": True, "why": "", "winner": first["winner"] if first else "", "turns": 0, "plays": [], "eliminated": [],
            "players": [dict(p) for p in first["players"]] if first else []}


# ---------- what is left

def forge_findings(report, game):
    """The plays that Forge could not do, or only with something that the list lacks, as questions."""
    out = []
    for n in summary(report, game)["notes"]:
        said = " ".join(x for x in n["notes"] if n["failed"] or MISSING.search(x))
        if said: out.append({"play": n["play"], "worth": n["failed"], "text": f"Forge's rules engine played the list from the start and had trouble here: {said} An earlier play may be missing or wrong."})
    return sorted(out, key=lambda f: not f["worth"])[:30]


def forge_verdict(info, record):
    """Whether the game is correct for Forge: its rules engine has to manage nearly all plays with what the list holds. What Forge guesses or puts right
    by itself doesn't count, because a video never tells everything: hands, targets, lands and mana that nobody mentioned, where a card went."""
    told = summary(info, record)
    wrong, late = {}, {n["play"] for n in told["notes"] if any(ENDED in x for x in n["notes"])}
    for n in told["notes"]:
        if n["play"] in late: continue
        said = n["notes"] if n["failed"] else [x for x in n["notes"] if IMPOSSIBLE.search(x)]
        if said: wrong.setdefault(n["play"], said)
    total = told["plays"] - len(late)
    if total < len(late): return {"checked": False}
    out = {"checked": True, "plays": total, "impossible": len(wrong),
           "notes": [f"turn {record['plays'][k]['turn']}, {record['plays'][k]['text']}: {' '.join(notes)}".strip(" :") for k, notes in list(wrong.items())[:NOTES]]}
    if len(wrong) > total * MOST_IMPOSSIBLE:
        out["problem"] = f"Forge could not play {len(wrong)} of {total} plays with what the list holds"
    return out


def known_cards(game):
    """The cards a deduced play may be about: the ones the game shows, and basic lands."""
    return BASIC | {c for p in game["players"] for c in p["commander"]} | {c for p in game["plays"] for c in p["cards"]} | \
        {c["card"] for p in game["plays"] for c in p.get("changes") or []}


def doubts(game):
    """What speaks against the whole game, next to the checks that every game goes through."""
    unsure = sum(not p.get("sure", True) for p in game["plays"])
    return [f"{unsure} of {len(game['plays'])} plays are not certain"] if unsure > MOST_UNSURE * len(game["plays"]) else []


def nearly(problems):
    """Whether single corrections may be enough for a game that did not pass. When much of it is missing, they are not."""
    return not any(re.search(r"^only \d+ plays|turns have no play|^\d+ players|plays are not certain", x) for x in problems)


def told(game, **more):
    """What the record says about how it was rebuilt."""
    kinds = [p.get("basis", "heard") for p in game["plays"]]
    return {**{k: kinds.count(k) for k in ("heard", "unproven", "deduced")}, **more}
