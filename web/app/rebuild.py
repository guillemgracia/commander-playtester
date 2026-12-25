"""Prepares a game from a video for Forge, whose rules engine then plays the list of plays from start to end (engine/docs/rebuild.md).

A list of plays says what the players did. Forge adds what follows from it: triggers, the stack, combat, tokens and life.
This part sorts the plays into turns, works out the order of the seats and gives every seat a deck.
"""
import json
import logging
import re
import threading
import time
from collections import Counter
from itertools import permutations

import httpx

from . import decks as dk
from . import judge

log = logging.getLogger("rebuild")

BASIC = {"W": "Plains", "U": "Island", "B": "Swamp", "R": "Mountain", "G": "Forest"}
INSTANT = re.compile(r"\bInstant\b")
DECK = 99


def plan(game, lists, know):
    """What the engine needs for this game: {"seats": [{"name", "dck", "listed"}], "turns", "out", "winner"}.
    `lists` holds the decklists that are known, {player: [{"name", "qty", "commander"}]}, and `know` gives the facts of a card."""
    names = [d["player"] for d in game["tags"]["decks"]]
    turns = into_turns(game, names, know)
    order = seating([t["seat"] for t in turns if t["seat"]], names)
    first = next((t["number"] for t in turns if t["seat"]), 1)
    if 1 < first <= len(order) and not judge.Case(game, know).rounds:      # nobody mentioned the turns before it
        order = order[-(first - 1):] + order[:-(first - 1)]
    at = {n: i for i, n in enumerate(order)}
    cards = card_names(game, lists)
    for t in turns:
        t["seat"] = at.get(t["seat"], -1)
        t["plays"] = [x for k in t["plays"] for x in steps(k, game["plays"][k], at, cards)]
    ends = []
    for e in game.get("eliminated") or []:
        if e["seat"] in at:
            until = [i for i, t in enumerate(turns) if t["number"] <= e["turn"]]
            ends.append({"seat": at[e["seat"]], "turn": until[-1] if until else 0})
    commanders = {d["player"]: d["commander"] for d in game["tags"]["decks"]}
    return {"seats": [{"name": n, "dck": deck(n, commanders[n], lists.get(n), game, know), "listed": bool(lists.get(n))} for n in order],
            "turns": turns, "out": ends, "winner": at.get(game.get("winner"), -1)}


# ---------- turns

def into_turns(game, names, know):
    """[{"number", "seat", "plays": [index]}], one for each turn in which something happened. seat is None when nothing tells whose turn it was."""
    case = judge.Case(game, know)
    out = []
    for k, p in enumerate(game["plays"]):
        if p["seat"] not in names:
            continue
        own = own_turn_only(p, know)
        last = out[-1] if out else None
        if not last or last["number"] != p["turn"] or case.rounds and own and last["seat"] not in (None, p["seat"]):
            out.append({"number": p["turn"], "seat": None if case.rounds else case.turn_of.get(p["turn"]), "plays": []})
            last = out[-1]
        if last["seat"] is None and own:
            last["seat"] = p["seat"]
        last["plays"].append(k)
    return out


def own_turn_only(play, know):
    """Whether the play can only happen in the player's own turn."""
    if play["action"] in ("land", "attack"):
        return True
    if play["action"] != "cast" or not play["cards"]:
        return False
    info = know(play["cards"][0])
    return bool(info) and not INSTANT.search(info["type_line"]) and not re.search(r"\bflash\b", info["text"] or "", re.I)


def seating(turns, names):
    """The players in turn order, starting with who went first: the order in which the turns of the list skip the fewest seats."""
    if not turns:
        return list(names)
    turns = [t for i, t in enumerate(turns) if not i or t != turns[i - 1]]
    pairs = Counter(zip(turns, turns[1:]))
    late = [n for n in names if n not in turns[:1]]
    late.sort(key=lambda n: turns.index(n) if n in turns else len(turns))

    def skipped(order):
        at = {n: i for i, n in enumerate(order)}
        return sum(((at[b] - at[a]) % len(order) - 1) * k for (a, b), k in pairs.items())
    return min(([turns[0], *rest] for rest in permutations(late)), key=skipped)


# ---------- plays

def card_names(game, lists):
    """Every card name that a text could mention, the longest first."""
    names = set(judge.card_names(game)) | {c["name"] for cards in lists.values() for c in cards or []}
    names |= {c["card"] for p in game["plays"] for c in p.get("changes") or [] if c.get("token")}
    return sorted((n for n in names if n), key=len, reverse=True)


def mentioned(text, names):
    out = []
    for n in names:
        for form in {n, n.split(" // ")[0]}:
            found = re.search(rf"(?<!\w){re.escape(form)}(?!\w)", text)
            if found:
                out.append(n)
                text = text[:found.start()] + "·" + text[found.end():]
                break
    return out


def steps(index, play, at, names):
    """The play as the engine wants it. A play that casts two spells becomes two."""
    text = play.get("text") or ""
    changes = [{"seat": at.get(c["seat"], -1), "card": c["card"], "count": max(1, min(int(c.get("count") or 1), 40)), "from": c["from"], "to": c["to"],
                "token": bool(c.get("token")), "controller": at.get(c.get("controller"), -1)} for c in play.get("changes") or []]
    base = {"index": index, "seat": at[play["seat"]], "action": play["action"], "text": text, "names": mentioned(text, names),
            "to": [i for n, i in at.items() if n != play["seat"] and re.search(rf"(?<!\w){re.escape(n)}(?!\w)", text)],
            "life": [{"seat": at[x["seat"]], "life": x["life"]} for x in play.get("life") or [] if x["seat"] in at]}
    if play["action"] not in ("land", "cast") or len(play["cards"]) < 2:
        return [{**base, "cards": list(play["cards"]), "changes": changes}]
    out = []
    for n, card in enumerate(play["cards"]):
        last = n == len(play["cards"]) - 1
        mine = [c for c in changes if c["card"] == card or last and c["card"] not in play["cards"]]
        out.append({**base, "cards": [card], "changes": mine, "life": base["life"] if last else []})
    return out


# ---------- decks

def deck(player, commander, listed, game, know):
    """The decklist, or the cards the player showed with basic lands for all the others."""
    if listed:
        return dk.to_dck(player, listed)
    shown, theirs = Counter(), set()
    for p in game["plays"]:
        for c in p.get("changes") or []:
            if c["seat"] == player and c["card"] and not c.get("token"):
                theirs.add(c["card"])
        if p["seat"] == player and p["action"] in ("land", "cast"):
            theirs.update(p["cards"][:1])
    for name in theirs - set(commander):
        shown[name] = 1
    colors = "".join(dict.fromkeys(c for n in commander for c in (know(n) or {}).get("colors") or "" if c in BASIC))
    lands = [BASIC[c] for c in colors] or ["Wastes"]
    for i in range(max(0, DECK - sum(shown.values()))):
        shown[lands[i % len(lands)]] += 1
    cards = [{"name": n, "qty": 1, "commander": 1} for n in commander] + [{"name": n, "qty": q, "commander": 0} for n, q in sorted(shown.items())]
    return dk.to_dck(player, cards)


# ---------- the queue

VERSION = 1             # a new number makes the app rebuild every game again
TIMEOUT = 300           # seconds, for all attempts of one game together
WAIT = 2 * 3600         # seconds until a trial is given up, because playtests may be in the queue before it


class Rebuilder:
    """Has Forge rebuild every video game once, and again when the game or VERSION changes. One at a time, so playtests go on."""

    def __init__(self, matches, engine, decklist=dk.archidekt_deck):
        self.matches, self.engine, self.decklist = matches, engine, decklist

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                self.sweep()
            except (httpx.HTTPError, dk.DeckError) as e:
                log.warning("rebuilding waits: %s", e)
            except Exception:
                log.exception("rebuilding failed")
            time.sleep(60)

    def sweep(self):
        videos = sorted(self.matches.videos.glob("*.json"))
        self.matches.drop_rebuilt({p.stem for p in videos})
        health = self.engine.health() or {}
        if not health.get("rebuilds"):
            return
        for path in [p for p in videos if not self.done(p, health)]:
            self.rebuild(path, health)

    def done(self, path, health):
        info = self.matches.rebuilt(path.stem)
        if info and info["stamp"] != path.stat().st_mtime_ns:
            return False
        if self.matches.noted(f"video:{path.stem}"):    # its steps must stay as they are, or the notes point to the wrong ones
            return True
        if not info or info["version"] != VERSION or info.get("engine", 1) != int(health["rebuilds"]):
            return False
        return not info["error"] and (info.get("report") or {}).get("status") != "timeout" or info.get("revision") == health.get("revision")      # a newer engine may manage it

    def lists(self, game):
        """The decklists linked in the game. One that is gone is left out."""
        out = {}
        for d in game["tags"]["decks"]:
            found = re.search(r"/decks/(\d+)", d.get("decklist") or "")
            if found:
                try:
                    out[d["player"]] = self.decklist(found[1])["cards"]
                except dk.DeckError as e:
                    log.warning("rebuilding without the decklist of %s: %s", d["player"], e)
        return out

    def rebuild(self, path, health):
        stamp, game = path.stat().st_mtime_ns, json.loads(path.read_text(encoding="utf-8"))
        info = {"version": VERSION, "engine": int(health["rebuilds"]), "revision": health.get("revision"), "stamp": stamp, "error": None}
        replay = record = None
        try:
            body = self.prepare(game)
            gid = f"video-{path.stem}-{stamp}"
            self.play(gid, body, info)
            if "report" in info:
                if info["error"]:
                    info["log"] = self.engine.log(gid)      # the whole error and the game up to it, since the engine forgets both
                if not info["error"]:
                    replay, record = self.engine.replay(gid), self.engine.rebuilt_record(gid)
                    if not replay:
                        info["error"] = "Forge wrote no replay of it"
                self.engine.cancel(gid)         # everything worth keeping is here now
        except (KeyError, TypeError, ValueError, AttributeError) as e:      # this game can't be read; the others can
            log.exception("rebuilding %s", path.stem)
            info["error"] = repr(e)
        self.matches.keep_rebuilt(path.stem, info, replay, record)

    def prepare(self, game):
        if missing := [n for n in judge.card_names(game) if not self.matches.db.card(n)]:
            self.matches.look_up(missing)
        return plan(game, self.lists(game), self.matches.db.card)

    def play(self, gid, body, info, limit=None):
        """Has Forge play it and puts what came of it in `info`."""
        info["seats"] = [s["name"] for s in body["seats"]]
        info["listed"] = [s["name"] for s in body["seats"] if s["listed"]]
        info["error"] = self.engine.rebuild(gid, {"seed": 1, "timeout_s": TIMEOUT, **body})
        if not info["error"]:
            r = self.wait(gid, limit)
            info["error"], info["report"] = r["error"], r.get("result")

    def trial(self, key, game):
        """(what Forge says about a game that isn't stored yet, its replay, its record), or None when it can't say."""
        health = self.engine.health() or {}
        if not health.get("rebuilds"): return None
        gid, info = f"trial-{key}-{time.time_ns()}", {"version": VERSION, "engine": int(health["rebuilds"]), "revision": health.get("revision")}
        replay = record = None
        try:
            self.play(gid, self.prepare(game), info, limit=WAIT)
            if not info["error"]: replay, record = self.engine.replay(gid), self.engine.rebuilt_record(gid)
        except (httpx.HTTPError, dk.DeckError, KeyError, TypeError, ValueError, AttributeError) as e:
            log.warning("Forge could not try %s: %s", key, e)
            info["error"] = repr(e)
        try: self.engine.cancel(gid)
        except httpx.HTTPError: pass
        if info["error"]: log.warning("Forge could not check %s: %s", key, info["error"])
        return None if info["error"] or not info.get("report") else (info, replay, record)

    def adopt(self, path, tried):
        """Keeps what a trial gave as the rebuilt game, now that the game is stored, so that Forge doesn't play it twice."""
        info, replay, record = tried
        if replay: self.matches.keep_rebuilt(path.stem, {**info, "stamp": path.stat().st_mtime_ns}, replay, record)

    def wait(self, gid, limit=None):
        until = time.time() + (limit or float("inf"))
        while True:
            if time.time() > until: raise dk.DeckError("the engine is busy")
            r = self.engine.get(gid)
            if r is None:
                raise dk.DeckError("the engine forgot the game")
            if r["status"] in ("done", "failed"):
                return r
            time.sleep(2)
