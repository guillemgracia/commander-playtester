"""What the judge finds in a game from a video goes back to the AI model, which looks at the transcript again.

The judge is plain code and only knows the record, so it can ask, not decide. The model answers with single corrections, and each
one needs words of the transcript as proof. Those words are looked up here, so a play that nobody mentioned can't get in.
"""
import json
import re

from .judge import certain
from .prompts import fill

WORDS = 4       # the shortest proof


def schema(game_schema, deduce=False):
    p = game_schema["properties"]
    def obj(**props): return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
    text, number = {"type": "string"}, {"type": "integer"}
    return obj(corrections={"type": "array", "items": obj(action={"type": "string", "enum": ["replace", "insert", "doubt", "repeated"]}, number=number,
                                                          evidence=text, **({"why": text} if deduce else {}), plays={"type": "array", "items": p["plays"]["items"]})},
               commanders=p["players"], winner=text, winner_evidence=text,
               eliminated={"type": "array", "items": obj(seat=text, turn=number, evidence=text)})


def request(prompt, facts, game, findings):
    """`prompt` is a version of "correction", and `facts` what is known of the video. It gets the list as it is, and the findings."""
    head = {k: game[k] for k in ("players", "winner", "turns", "eliminated")}
    rows = "\n".join(f"{i}: " + json.dumps({k: v for k, v in p.items() if k != "issues"}, ensure_ascii=False) for i, p in enumerate(game["plays"], 1))
    asked = "\n".join("- " + (f"play {f['play'] + 1}: " if f["play"] is not None else "") + f["text"] for f in findings)
    return fill(prompt, {**facts, "list": json.dumps(head, ensure_ascii=False) + "\n" + rows, "findings": asked})


def _words(text):
    return re.findall(r"[a-z0-9]+", re.sub(r"\[[\d:.]*\]", " ", text.lower()).replace("'", ""))


class Transcript:
    def __init__(self, text):
        w = _words(text)
        self.threes = set(zip(w, w[1:], w[2:]))

    def says(self, quote):
        """Whether these words are in it. A few may differ, because models tidy up what they copy."""
        w = _words(quote)
        if len(w) < WORDS: return False
        parts = list(zip(w, w[1:], w[2:]))
        return sum(p in self.threes for p in parts) >= 0.6 * len(parts)


def same(a, b):
    return all(a[k] == b[k] for k in ("turn", "seat", "action", "cards"))


def apply(game, answer, transcript, deduce=()):
    """(the corrected game, how many corrections were used). The given game stays as it is.
    `deduce` holds the cards that an added play without proof may be about. Such plays are marked."""
    plays, used = [json.loads(json.dumps(p)) for p in game["plays"]], 0
    new, after, gone = {}, {}, set()
    names = [p["name"] for p in game["players"]]
    for c in answer["corrections"]:
        n, kind = c["number"], c["action"]
        if not (0 if kind == "insert" else 1) <= n <= len(plays): continue
        given = [p for p in c["plays"] if p["seat"] in names]
        if kind == "doubt":
            if not certain(plays[n - 1]): continue
            plays[n - 1]["sure"] = False
        elif kind == "repeated":
            near = [i for i in range(max(1, n - 3), min(len(plays), n + 3) + 1) if i != n and i not in gone and same(plays[i - 1], plays[n - 1])]
            if not near: continue
            gone.add(n)
        elif kind == "insert" and given and c.get("why") and not transcript.says(c["evidence"]):
            given = [{**p, "sure": False, "basis": "deduced"} for p in given if {*p["cards"], *(x["card"] for x in p["changes"] if x["card"] and not x["token"])} <= set(deduce)]
            if not given: continue
            after.setdefault(n, []).extend(given)
        elif not given or not transcript.says(c["evidence"]): continue
        elif kind == "replace":
            if n in new: continue
            new[n] = given[:1]
        else: after.setdefault(n, []).extend(given)
        used += 1
    out = list(after.get(0, []))
    for n, p in enumerate(plays, 1):
        out += [] if n in gone else new.get(n, [p])
        out += after.get(n, [])
    result = {**game, "plays": out, "players": [dict(p) for p in game["players"]], "eliminated": list(game["eliminated"])}
    for c in answer["commanders"]:
        for p in result["players"]:
            if p["name"] == c["name"] and c["commander"] and c["commander"] != p["commander"]:
                p["commander"] = c["commander"]
                used += 1
    if answer["winner"] in names and answer["winner"] != game["winner"] and transcript.says(answer["winner_evidence"]):
        result["winner"] = answer["winner"]
        used += 1
    for e in answer["eliminated"]:
        row = {"seat": e["seat"], "turn": e["turn"]}
        if e["seat"] in names and row not in result["eliminated"] and transcript.says(e["evidence"]):
            result["eliminated"] = [x for x in result["eliminated"] if x["seat"] != e["seat"]] + [row]
            used += 1
    return result, used
