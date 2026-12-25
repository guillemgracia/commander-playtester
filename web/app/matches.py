"""Finished matches of every source, turned into one replay format that the table view plays back.

A replay is a header, the cards by id, and frames. A frame holds only what changed: a zone that is present replaces the
whole zone. Forge writes this format itself; games recorded as choices or as lists of plays are converted here.
"""
import gzip
import json
import logging
import os
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

log = logging.getLogger("matches")

ZONES = ("hand", "library", "battlefield", "graveyard", "exile", "command")
MAX_REPLAY = 64 << 20
NOT_PERMANENT = re.compile(r"\b(Instant|Sorcery)\b")


class Table:
    """The table while it is being rebuilt. `frame` writes down what changed since the frame before."""

    def __init__(self, seats):
        self.seats, self.zones, self.players = seats, {"stack": []}, {str(i): {} for i in range(len(seats))}
        for i in range(len(seats)):
            self.zones.update({f"{i}/{z}": [] for z in ZONES})
        self.cards, self.frames, self.turn, self.phase, self.active = {}, [], 0, "", None
        self._new, self._zones, self._players, self._n = {}, {}, {}, 0

    def card(self, name, **facts):
        self._n += 1
        cid = str(self._n)
        self.cards[cid] = self._new[cid] = {"name": name, **{k: v for k, v in facts.items() if v}}
        return {"id": cid}

    def find(self, cid):
        return next(((key, i) for key, zone in self.zones.items() for i, c in enumerate(zone) if c["id"] == cid), None)

    def move(self, entry, key):
        at = self.find(entry["id"])
        if at:
            del self.zones[at[0]][at[1]]
        self.zones[key].append(entry)

    def frame(self, kind, text, seat=None, focus=(), always=False, quiet=False):
        """`always` writes the frame even when nothing changed, `quiet` lets changes that only touch hands and library sizes wait for the next one."""
        zones = {k: json.dumps(v) for k, v in self.zones.items()}
        players = {k: json.dumps(v) for k, v in self.players.items()}
        changed = {k: json.loads(v) for k, v in zones.items() if self._zones.get(k) != v}
        people = {k: json.loads(v) for k, v in players.items() if self._players.get(k) != v}
        news = any({**json.loads(self._players.get(k, "{}")), "library_size": 0} != {**v, "library_size": 0} or not quiet
                   for k, v in people.items()) or any(not (quiet and k.endswith("/hand")) for k in changed)
        if not (news or always or not self.frames):
            return
        self.frames.append({"turn": self.turn, "phase": self.phase, "active": self.active, "seat": seat, "kind": kind, "text": text,
                            "focus": list(focus), "cards": self._new, "zones": changed, "players": people})
        self._new, self._zones, self._players = {}, zones, players


def replay(table, winner, unknown):
    return {"seats": table.seats, "winner": winner, "unknown": unknown, "frames": table.frames}


# ---------- games recorded as choices (mage-bench): a snapshot of the table before each choice

def from_choices(lines):
    head, choices = lines[0], [x for x in lines[1:] if x["type"] == "choice"]
    names = [s["name"] for s in head["seats"]]
    commanders = [s.get("commander") or [] for s in head["seats"]]
    table, hands = Table(names), _known_hands(choices, names)
    for n, choice in enumerate(choices):
        before = choices[n - 1] if n else None
        _snapshot(table, choice["state"], names, commanders, hands[n], before)
    if choices:
        winner = head.get("winner")
        seat = names.index(winner) if winner in names else None
        last = choices[-1]
        text = _what(last)
        table.frame("other", text[1], names.index(last["seat"]), always=True)
        table.frame("end", f"{winner} wins" if winner else "The recording ends without a winner", seat, always=True)
    unknown = ["library", "exile"]
    return replay(table, names.index(head["winner"]) if head.get("winner") in names else None, unknown)


def _known_hands(choices, names):
    """For each choice, each seat's hand as names: its last one seen, corrected with the next one seen."""
    out, last = [], {n: None for n in names}
    upcoming = {n: [] for n in names}
    for i, c in enumerate(choices):
        if "hand" in c["state"]:
            upcoming[c["seat"]].append(i)
    for i, c in enumerate(choices):
        sizes = {p["name"]: p.get("hand_size") for p in c["state"]["players"]}
        row = {}
        for name in names:
            if name == c["seat"] and "hand" in c["state"]:
                last[name] = [(x["name"], x.get("type")) for x in c["state"]["hand"]]
                upcoming[name] = [k for k in upcoming[name] if k > i]
            row[name] = _fit(last[name], sizes.get(name), next(
                ([x["name"] for x in choices[k]["state"]["hand"]] for k in upcoming[name][:1]), None))
        out.append(row)
    return out


def _fit(hand, size, later):
    """A hand of `size` cards from the last one seen: cards still there later stay first, unseen ones are None."""
    if size is None:
        return hand or []
    hand = list(hand or [])
    if len(hand) > size and later is not None:
        left, keep = Counter(later), []
        for card in hand:
            if left[card[0]] > 0:
                left[card[0]] -= 1
                keep.append(card)
        hand = keep
    if len(hand) > size:        # cannot tell which cards left
        hand = []
    return hand + [None] * (size - len(hand))


def _what(choice):
    """(kind, text, card name) of a choice, for people."""
    seat, chosen, kind = choice["seat"], choice.get("chosen"), choice["decision"]
    options = {o.get("id"): o for o in choice.get("options") or []}
    if kind == "mulligan":
        return "start", f"{seat} {'keeps the opening hand' if chosen else 'takes a mulligan'}", None
    if kind == "play":
        o = options.get(chosen) or {}
        if not o.get("card"):
            return "pass", f"{seat} passes", None
        does = {"land": "plays", "spell": "casts"}.get(o.get("kind"), "uses")
        return {"land": "land", "spell": "cast"}.get(o.get("kind"), "ability"), f"{seat} {does} {o['card']}", o["card"]
    if kind in ("attack", "block"):
        mine = {str(c["id"]): c["name"] for c in choice.get("attackers" if kind == "attack" else "blockers") or []}
        theirs = {str(c["id"]): c["name"] for c in choice.get("defenders" if kind == "attack" else "attackers") or []}
        pairs = [f"{theirs.get(str(b), 'someone')} with {mine.get(str(a), 'a creature')}" for a, b in (chosen or {}).items()]
        verb = "attacks" if kind == "attack" else "blocks"
        return kind, f"{seat} {verb} {', '.join(pairs)}" if pairs else f"{seat} does not {verb[:-1]}", None
    picked = [str((options.get(c) or {}).get("text", c)) for c in (chosen if isinstance(chosen, list) else [chosen])]
    return "other", f"{seat} chooses {', '.join(picked)[:200]}" if chosen is not None else f"{seat} chooses", None


def _snapshot(table, state, names, commanders, hands, before):
    """Moves the table to a recorded state, one card per frame, matching cards by name since they have no ids."""
    kind, text, played = _what(before) if before else ("start", "The players draw their opening hands", None)
    actor = names.index(before["seat"]) if before else None
    if kind == "cast":           # first onto the stack, then wherever the next snapshot has it
        name = next((c["name"] for c in table.cards.values() if c["name"] == played), played)
        entry = next(({"id": e["id"]} for z in ("hand", "command", "graveyard", "exile") for e in table.zones[f"{actor}/{z}"]
                      if table.cards[e["id"]]["name"] == name), None) or table.card(name)
        table.move(entry, "stack")
        table.frame(kind, text, actor, [entry["id"]])
        text = None
    old = {key: list(zone) for key, zone in table.zones.items()}
    pool, target, facts = {}, {"stack": []}, {}

    def wanted():
        for p in state["players"]:
            i = names.index(p["name"])
            for z in ("battlefield", "graveyard", "exile", "command"):
                for c in p.get(z) or []:
                    yield f"{i}/{z}", c["name"], c
            for c in hands[p["name"]]:
                yield f"{i}/hand", c[0] if c else "", {"type": c[1]} if c else {}
            here = {c["name"] for z in ("battlefield", "graveyard", "exile", "command") for c in p.get(z) or []}
            for name in commanders[i] if "command" not in p else []:
                if name not in here and name not in {c[0] for c in hands[p["name"]] if c} and name not in on_other_side(p["name"]):
                    yield f"{i}/command", name, {}

    def on_other_side(owner):
        return {c["name"] for p in state["players"] if p["name"] != owner for c in p["battlefield"]}

    slots = [(key, name, c) for key, name, c in wanted()]
    for key, zone in old.items():
        for e in zone:
            pool.setdefault(table.cards[e["id"]]["name"], []).append((key, e))
    found = [None] * len(slots)
    # cards that did not move, then cards that moved within a seat, then across the table
    for same in (lambda a, b: a == b, lambda a, b: a.split("/")[0] == b.split("/")[0], lambda a, b: True):
        for n, (key, name, _) in enumerate(slots):
            if found[n] is None:
                hit = next((x for x in pool.get(name, []) if same(x[0], key) and (name or x[0] == key)), None)
                if hit:
                    pool[name].remove(hit)
                    found[n] = hit
    # an unseen card in hand that now shows up somewhere is the same card
    for n, (key, name, c) in enumerate(slots):
        if found[n] is None and name:
            hit = next((x for x in pool.get("", []) if x[0] == key.split("/")[0] + "/hand"), None)
            if hit:
                pool[""].remove(hit)
                table.cards[hit[1]["id"]] = table._new[hit[1]["id"]] = {"name": name, **({"type": c["type"]} if c.get("type") else {})}
                found[n] = hit
    if state.get("stack") and played:
        target["stack"] = [{"id": e["id"]} for key, e in pool.get(played, []) if key == "stack"]
    moves = []
    for n, (key, name, c) in enumerate(slots):
        entry = {"id": found[n][1]["id"]} if found[n] else table.card(name, type=c.get("type"))
        if key.endswith("battlefield"):
            if c.get("tapped"):
                entry["tapped"] = True
            if c.get("power") is not None:
                entry["pt"] = f"{c['power']}/{c['toughness']}"
        target.setdefault(key, []).append(entry)
        facts[entry["id"]] = entry
        if not found[n] or found[n][0] != key:
            moves.append((entry, found[n][0] if found[n] else None, key))
    if before and before["decision"] == "attack":
        _mark(table, facts, target, before, names)
    turn, new_turn = state.get("turn", 0), state.get("turn", 0) != table.turn
    table.phase = state.get("phase") or ""
    for zone in table.zones.values():       # taps, sizes and attacks of what stays
        for k, e in enumerate(zone):
            if e["id"] in facts:
                zone[k] = facts[e["id"]]
    if not table.frames:
        moves = []
    # a card that is drawn is not news; a card that changes zone gets a frame of its own, the one just played first
    shown = [m for m in moves if not (m[2].endswith("/hand") and m[1] is None) and (m[1] or not m[2].endswith("/command"))]
    shown.sort(key=lambda m: table.cards[m[0]["id"]]["name"] != played)
    for n, (entry, _, key) in enumerate(shown):
        name, seat = table.cards[entry["id"]]["name"], int(key.split("/")[0])
        table.move(entry, key)
        if text is not None and (name == played or n == 0 and kind != "pass" and not played):
            table.frame(kind, text, actor, [entry["id"]])
            text = None
        else:
            table.frame("move", _went(name, names[seat], key.split("/")[1]), seat, [entry["id"]])
    done = text is None
    table.active = names.index(state["active"]) if state.get("active") in names else table.active
    table.turn = turn
    table.zones = {k: target.get(k, []) for k in table.zones}
    for p in state["players"]:
        table.players[str(names.index(p["name"]))] = {
            "life": p.get("life"), **({"library_size": p["library_size"]} if "library_size" in p else {}),
            **({"lost": True} if p.get("lost") else {}),
            **({"commander_damage": p["commander_damage_taken"]} if p.get("commander_damage_taken") else {})}
    if new_turn and table.active is not None:
        if not done and kind != "pass":
            table.frame(kind, text, actor)
        table.frame("turn", f"Turn {turn}: {names[table.active]}", table.active, always=True)
    elif done:
        table.frame("other", table.frames[-1]["text"], actor, quiet=True)
    else:
        table.frame(kind, text, actor, always=kind not in ("pass", "other"), quiet=True)


def _went(name, whose, zone):
    name = name or "A card"
    return {"battlefield": f"{name} enters the battlefield for {whose}", "hand": f"{name} goes to {whose}'s hand",
            "command": f"{name} returns to the command zone", "library": f"{name} goes into {whose}'s library",
            "exile": f"{name} is exiled", "stack": f"{name} goes on the stack"}.get(zone, f"{name} goes to {whose}'s graveyard")


def _mark(table, facts, target, choice, names):
    """Shows who attacks whom, matching the attackers by name."""
    attackers = {str(c["id"]): c["name"] for c in choice.get("attackers") or []}
    defenders = {str(c["id"]): c["name"] for c in choice.get("defenders") or []}
    mine = target.get(f"{names.index(choice['seat'])}/battlefield", [])
    for a, d in (choice.get("chosen") or {}).items():
        hit = next((e for e in mine if table.cards[e["id"]]["name"] == attackers.get(str(a)) and "attacking" not in e), None)
        if hit and defenders.get(str(d)) in names:
            hit["attacking"] = names.index(defenders[str(d)])


# ---------- games written down from videos: a list of plays with the cards that moved

def from_plays(game, types):
    decks = game["tags"]["decks"]
    names = [d["player"] for d in decks]
    table = Table(names)
    for i, d in enumerate(decks):
        table.players[str(i)] = {"life": 40}
        table.zones[f"{i}/command"] = [table.card(c, type=types.get(c)) for c in d["commander"]]
    table.frame("start", "The game begins")
    for number, play in enumerate(game["plays"]):
        written = len(table.frames)
        seat = names.index(play["seat"]) if play["seat"] in names else None
        if play["turn"] != table.turn:
            table.turn, table.active = play["turn"], seat
            table.frame("turn", f"Turn {play['turn']}: {play['seat']}", seat, always=True)
        for zone in table.zones.values():
            for e in zone:
                e.pop("attacking", None)
        text = play["text"] + ("" if play.get("sure", True) else " (not heard, worked out from other plays)" if play.get("basis") == "deduced" else " (not certain)")
        moves, first = [m for m in play.get("changes") or [] if m["seat"] in names], True
        if play["action"] == "cast" and seat is not None and play["cards"]:
            name = play["cards"][0]
            entry = _pick(table, seat, ("command", "hand"), name, types)
            table.move(entry, "stack")
            table.frame("cast", text, seat, [entry["id"]])
            first = False
            if not any(m["card"] == name for m in moves):
                table.move(entry, f"{seat}/{'graveyard' if NOT_PERMANENT.search(types.get(name) or '') else 'battlefield'}")
        elif play["action"] == "attack" and seat is not None:
            for name in play["cards"]:
                for e in table.zones[f"{seat}/battlefield"]:
                    if table.cards[e["id"]]["name"] == name:
                        e["attacking"] = -1       # whom is only in the text
                        break
        for m in moves:
            owner = names.index(m["seat"])
            side = names.index(m["controller"]) if m.get("controller") in names else owner
            if not m["card"]:                     # unseen cards: only the text tells
                continue
            for _ in range(max(1, min(int(m.get("count") or 1), 40))):
                entry = None
                if m["from"] != "none":
                    entry = _pick(table, owner, ("stack", m["from"]), m["card"], types, m.get("token"))
                entry = {"id": (entry or table.card(m["card"], type=types.get(m["card"]), token=bool(m.get("token"))))["id"]}
                if m["to"] in ("none", "library"):
                    at = table.find(entry["id"])
                    if at:
                        del table.zones[at[0]][at[1]]
                elif m["to"] == "stack":
                    table.move(entry, "stack")
                else:
                    table.move(entry, f"{side if m['to'] == 'battlefield' else owner}/{m['to']}")
                shown = text if first else _went(m["card"], names[side], m["to"]) if m["to"] != "none" else f"{m['card']} is gone"
                table.frame({"land": "land", "ability": "ability"}.get(play["action"], "move") if first else "move", shown, seat, [entry["id"]])
                first = False
        for x in play.get("life") or []:
            if x["seat"] in names:
                table.players[str(names.index(x["seat"]))]["life"] = x["life"]
        table.frame(play["action"] if first else "other", text, seat, always=first)
        for f in table.frames[written:]:
            if f["kind"] != "turn":
                f["play"] = number          # so the judge's errors can point at a step
        for out in game.get("eliminated") or []:
            if out["seat"] in names and out["turn"] < play["turn"]:
                table.players[str(names.index(out["seat"]))]["lost"] = True
    winner = names.index(game["winner"]) if game.get("winner") in names else None
    for out in game.get("eliminated") or []:
        if out["seat"] in names:
            table.players[str(names.index(out["seat"]))]["lost"] = True
    table.frame("end", f"{game['winner']} wins" if winner is not None else "The game ends", winner, always=True)
    return replay(table, winner, ["hand", "library"])


def _pick(table, seat, zones, name, types, token=False):
    """The entry of this card in the first of these zones that holds it, looking at other battlefields last."""
    keys = [z if z == "stack" else f"{seat}/{z}" for z in zones]
    if "battlefield" in zones:
        keys += [k for k in table.zones if k.endswith("/battlefield")]
    for key in keys:
        for e in table.zones[key]:
            if table.cards[e["id"]]["name"] == name:
                return {"id": e["id"]}
    return table.card(name, type=types.get(name), token=token)


# ---------- Forge writes replays itself

def from_forge(lines, names):
    head = lines[0]
    if head.get("type") != "replay" or head.get("v") != 1:
        raise ValueError("unknown replay version")
    seats = dict(zip(head["seats"], names))
    swap = re.compile("|".join(rf"\b{re.escape(s)}\b" for s in seats))
    def named(x):
        if isinstance(x, str):
            return swap.sub(lambda m: seats[m[0]], x)
        return [named(y) for y in x] if isinstance(x, list) else {k: named(v) for k, v in x.items()} if isinstance(x, dict) else x
    for f in lines[1:]:
        f["text"] = named(f.get("text") or "")
        if "why" in f:
            f["why"] = named(f["why"])
    return {"seats": names, "winner": head.get("winner"), "unknown": head.get("unknown") or [], "frames": lines[1:]}


# ---------- the list

def from_rebuild(shown, info, game):
    """A rebuilt game: what the hands and libraries hold is a guess, and the steps say which play of the list they belong to."""
    step = {p["frame"]: p["index"] for p in reversed(info["report"]["plays"]) if p.get("frame") is not None}
    play = None
    for n, f in enumerate(shown["frames"]):
        play = step.get(n, play)
        if play is not None:
            f["play"] = play
    w = game.get("winner")
    return {**shown, "unknown": ["hand", "library"], "winner": info["seats"].index(w) if w in info["seats"] else None}


def summary(info, game):
    """What to tell people about a rebuilt game: the plays that did not go as the list says, and how much was guessed."""
    report, plays, seats = info["report"], game["plays"], info["seats"]

    def names(text):
        return re.sub(r"\bSeat(\d)\b", lambda m: seats[int(m[1]) - 1] if int(m[1]) <= len(seats) else m[0], text)
    states = {}
    for p in report["plays"]:       # a play that casts two spells is two steps
        if p["state"] != "played" or p["index"] not in states:
            states[p["index"]] = p["state"]
    return {"told": False, "plays": len(states), "fits": sum(s in ("played", "told") for s in states.values()), "failed": sum(s == "failed" for s in states.values()),
            "notes": [{"play": p["index"], "turn": plays[p["index"]]["turn"], "text": plays[p["index"]]["text"], "failed": p["state"] == "failed",
                       "notes": [names(n) for n in p["notes"]]} for p in report["plays"] if p.get("notes")],
            "remarks": [names(r) for r in report["remarks"]], "guesses": report["guesses"], "corrections": report["corrections"],
            "unlisted": [n for n in seats if n not in info["listed"]], "timed_out": report["status"] == "timeout"}


def read_lines(path):
    with gzip.open(path, "rb") as f:
        raw = f.read(MAX_REPLAY + 1)
    if len(raw) > MAX_REPLAY:
        raise ValueError("replay too large")
    return [json.loads(x) for x in raw.decode().splitlines() if x.strip()]


@lru_cache(maxsize=2000)
def _mage_row(path, _):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        g = json.loads(f.readline())
    return {"id": "mage:" + Path(path).name.removesuffix(".jsonl.gz"), "source": "mage", "title": "", "date": _date(g["id"]),
            "players": [{"name": s["name"], "commander": s.get("commander") or [], "deck": s.get("deck")} for s in g["seats"]],
            "winner": g.get("winner"), "turns": g.get("turns"), "finished": bool(g.get("finished")), "url": g.get("source_url")}


def _date(text):
    m = re.search(r"(20\d\d)(\d\d)(\d\d)", text)
    return "-".join(m.groups()) if m else ""


@lru_cache(maxsize=2000)
def _video(path, _):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _video_row(path, stamp):
    g = _video(path, stamp)
    src = g["tags"]["source"]
    return {"id": "video:" + Path(path).stem, "source": "video", "title": src.get("title") or "", "date": src.get("published") or "",
            "channel": src.get("channel"), "url": src.get("url"), "winner": g.get("winner"), "turns": g.get("turns"), "finished": True,
            "players": [{"name": d["player"], "commander": d["commander"], "bracket": d.get("bracket")} for d in g["tags"]["decks"]]}


class Matches:
    def __init__(self, db, data, library, look_up=lambda names: None):
        self.db, self.look_up = db, look_up
        self.videos, self.replays, self.library = Path(data) / "matches", Path(data) / "replays", Path(library)
        self.rebuilds = Path(data) / "rebuilt"
        self.noted = lambda match_id: False     # whether somebody wrote notes about its steps
        self.levels = dict              # how well the AI played, by "forge:<game>-<seed>"; the training database knows
        self.commanders = lru_cache(maxsize=5000)(self._commanders)      # a card list never changes, and reading thousands is slow

    # Forge replays are kept as files next to the database, named like the engine's game id
    def replay_path(self, game):
        return self.replays / f"{game['id']}-{game['seed']}.jsonl.gz"

    def keep(self, game, raw):
        self.replays.mkdir(parents=True, exist_ok=True)
        path = self.replay_path(game)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(raw)
        os.replace(tmp, path)

    # Video games that Forge played again from their list of plays, see rebuild.py: what came of it, the replay and the choices
    def rebuilt(self, key):
        """What is known about the rebuilt game, or None when it wasn't tried."""
        path = self.rebuilds / f"{key}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def rebuilt_path(self, key, kind="replay"):
        return self.rebuilds / f"{key}.{kind}.jsonl.gz"

    def keep_rebuilt(self, key, info, replay, record):
        self.rebuilds.mkdir(parents=True, exist_ok=True)
        for raw, path in ((replay, self.rebuilt_path(key)), (record, self.rebuilt_path(key, "record")), (json.dumps(info, ensure_ascii=False).encode(), self.rebuilds / f"{key}.json")):
            if raw is None:
                path.unlink(missing_ok=True)
                continue
            part = path.with_suffix(".part")
            part.write_bytes(raw)
            os.replace(part, path)

    def drop_rebuilt(self, keep):
        """Removes the rebuilt games whose video game is gone."""
        for path in self.rebuilds.glob("*.json"):
            if path.stem not in keep:
                for p in (path, self.rebuilt_path(path.stem), self.rebuilt_path(path.stem, "record")):
                    p.unlink(missing_ok=True)

    def forget(self, games):
        for g in games:
            self.replay_path(g).unlink(missing_ok=True)
            self.db.run("DELETE FROM judgements WHERE match_id=?", f"forge:{g['id']}")      # the id can be used again

    def _files(self, folder, pattern, read):
        rows = []
        for p in folder.glob(pattern):
            try:
                rows.append(read(str(p), p.stat().st_mtime_ns))
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
                log.warning("skipping %s: %r", p.name, e)
        return sorted(rows, key=lambda r: r["date"], reverse=True)

    def _forge(self):
        have = {p.name.removesuffix(".jsonl.gz") for p in self.replays.glob("*.jsonl.gz")}
        rows = []
        for g in self.db.all("SELECT g.id, g.seed, g.hero, g.seats, g.result, r.created, r.deck_id FROM games g JOIN runs r"
                             " ON r.id=g.run_id WHERE g.status='done' ORDER BY g.id DESC") if have else []:
            if f"{g['id']}-{g['seed']}" in have:
                rows.append(self._forge_row(g))
        return rows

    def _commanders(self, snapshot):
        return tuple(c["name"] for c in self.db.cards(snapshot) if c["commander"])

    def _forge_row(self, g):
        seats, result = json.loads(g["seats"]), json.loads(g["result"])
        names = unique([s["name"] for s in seats])
        players = [{"name": n, "ai": s["ai"], "commander": list(self.commanders(s["snapshot"])),
                    "yours": i == g["hero"]} for i, (n, s) in enumerate(zip(names, seats))]
        w = result.get("winner")
        return {"id": f"forge:{g['id']}", "seed": g["seed"], "source": "forge", "title": "", "created": g["created"], "players": players, "date": "",
                "winner": names[w] if isinstance(w, int) else None, "turns": result.get("turns"), "finished": not result.get("timed_out")}

    def rows(self):
        return [*self._forge(), *self._files(self.videos, "*.json", _video_row), *self._files(self.library, "*.jsonl.gz", _mage_row)]

    def list(self, q="", source="", offset=0, limit=40, play=None):
        levels = self.levels()
        rows = [{**r, "play": levels.get(f"{r['id']}-{r.get('seed')}")} for r in self.rows()]
        counts = Counter(r["source"] for r in rows)
        for word in q.lower().split():
            rows = [r for r in rows if word in json.dumps([r["title"], r.get("channel"), r["players"]], ensure_ascii=False).lower()]
        rows = [r for r in rows if (not source or r["source"] == source) and (play is None or r["play"] == play)]
        return {"counts": counts, "total": len(rows), "matches": [{**r, "score": self.score(r["id"])} for r in rows[offset:offset + limit]]}

    def record(self, match_id):
        """A video game as it was written down, or None."""
        path = self.videos / f"{match_id.removeprefix('video:')}.json"
        if not re.fullmatch(r"video:[\w.-]+", match_id) or not path.exists():
            return None
        return _video(str(path), path.stat().st_mtime_ns)

    def exists(self, match_id):
        source, _, key = match_id.partition(":")
        if not re.fullmatch(r"[\w.-]+", key):
            return False
        if source == "forge":
            g = key.isdigit() and self.db.one("SELECT id, seed FROM games WHERE id=? AND status='done'", int(key))
            return bool(g) and self.replay_path(g).exists()
        return source == "mage" and (self.library / f"{key}.jsonl.gz").exists() or source == "video" and (self.videos / f"{key}.json").exists()

    def score(self, match_id, rules=None):
        """What the judge gave the match: 0 good, 1 simple mistake, 2 invalid. None when it wasn't judged since it last changed,
        or not by these rules."""
        row = self.db.one("SELECT score, created FROM judgements WHERE match_id=?1 AND (?2 IS NULL OR model=?2)", match_id, rules)
        path = self.videos / f"{match_id.removeprefix('video:')}.json"
        if not row or match_id.startswith("video:") and path.stat().st_mtime > row["created"]:      # read again since
            return None
        return row["score"]

    def get(self, match_id, told=False):
        """The match with its replay, or None. A video game that Forge has rebuilt comes that way, unless `told` asks for the plain list of plays."""
        source, _, key = match_id.partition(":")
        if not re.fullmatch(r"[\w.-]+", key):
            return None
        if source == "forge" and key.isdigit():
            g = self.db.one("SELECT g.id, g.seed, g.hero, g.seats, g.result, r.created, r.deck_id FROM games g JOIN runs r ON r.id=g.run_id"
                            " WHERE g.id=? AND g.status='done'", int(key))
            if not g or not self.replay_path(g).exists():
                return None
            row = self._forge_row(g)
            return {**row, "replay": from_forge(read_lines(self.replay_path(g)), [p["name"] for p in row["players"]])}
        if source == "mage" and (path := self.library / f"{key}.jsonl.gz").exists():
            return {**_mage_row(str(path), path.stat().st_mtime_ns), "replay": from_choices(read_lines(path))}
        if source == "video" and (path := self.videos / f"{key}.json").exists():
            stamp = path.stat().st_mtime_ns
            game = _video(str(path), stamp)
            info = self.rebuilt(key)
            ready = bool(info) and info["stamp"] == stamp and not info["error"] and self.rebuilt_path(key).exists()
            if ready and not told:
                row = _video_row(str(path), stamp)
                players = {p["name"]: p for p in row["players"]}
                shown = from_forge(read_lines(self.rebuilt_path(key)), info["seats"])
                return {**row, "players": [players[n] for n in info["seats"]], "replay": from_rebuild(shown, info, game), "rebuild": summary(info, game)}
            names = {c for d in game["tags"]["decks"] for c in d["commander"]} | {c for p in game["plays"] for c in p["cards"]}
            known = {n: self.db.card(n) for n in names}
            if missing := [n for n, c in known.items() if not c]:
                self.look_up(missing)       # card types decide where a spell ends up
                known.update({n: self.db.card(n) for n in missing})
            return {**_video_row(str(path), stamp), "replay": from_plays(game, {n: c["type_line"] for n, c in known.items() if c}),
                    "rebuild": {"told": True} if ready else None}
        return None


def unique(names):
    """Two seats can hold the same deck."""
    out = []
    for n in names:
        k, name = 1, n
        while name in out:
            k += 1
            name = f"{n} ({k})"
        out.append(name)
    return out
