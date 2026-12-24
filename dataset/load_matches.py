"""Reads the training database that the app builds (`matches.db`, downloaded under Training data). Needs only Python.

    from load_matches import Library

    with Library("matches.db") as lib:
        for match in lib.matches(split="train", source="forge", bracket=3):
            for choice in match.choices(player="heuristic"):
                ...    # choice["state"], choice["options"], choice["chosen"], choice["won"]

`python3 load_matches.py matches.db` prints what is inside. The tables are described in README.md.
"""
import collections
import gzip
import json
import sqlite3
import sys


class Match:
    """One match: its columns as a dict in `info`, its `seats`, the person's `notes`, and its plays, which are
    unpacked only when asked for."""

    def __init__(self, lib, info):
        self._lib, self.info, self.id = lib, info, info["id"]
        self.seats = lib.rows("SELECT * FROM seats WHERE match_id=? ORDER BY seat", self.id)
        for s in self.seats:
            s["commander"], s["stats"] = json.loads(s["commander"]), json.loads(s["stats"])
            s["ai_weak"] = json.loads(s["ai_weak"]) if s["ai_weak"] else s["ai_weak"]
        played = {r["seat"]: r for r in lib.rows("SELECT seat, level, signs FROM misplays WHERE match_id=?", self.id)}
        for s in self.seats:        # how well the AI played: None when it can't be told
            r = played.get(s["seat"])
            s["ai_level"], s["ai_signs"] = (r["level"], json.loads(r["signs"])) if r else (None, [])
        self.notes = lib.rows("SELECT * FROM notes WHERE match_id=? ORDER BY step IS NOT NULL, step, id", self.id)
        for n in self.notes:
            n["moment"] = json.loads(n["moment"])

    def __repr__(self):
        return f"<Match {self.id}: {' vs '.join(' + '.join(s['commander']) or s['name'] for s in self.seats)}>"

    def raw(self):
        """The record as it was written: a list of lines for `choices`, one dict for `plays`."""
        text = gzip.decompress(self._lib.rows("SELECT data FROM records WHERE match_id=?", self.id)[0]["data"]).decode()
        return json.loads(text) if self.info["record_kind"] == "plays" else [json.loads(x) for x in text.split("\n") if x.strip()]

    def choices(self, player=None, decision=None, real=False):
        """The choices in order (engine/docs/decision-format.md), each with `match`, `seat_index`, `player`, `bracket`, `won` and the
        person's `notes` about it added.
        `real` leaves out plays that offered nothing but passing. A video game has no choices; see `raw`."""
        if self.info["record_kind"] != "choices":
            return
        seats = {s["record_name"]: s for s in self.seats}
        for c in self.raw()[1:]:
            s = seats[c["seat"]]
            if (player and s["player"] not in _set(player)) or (decision and c["decision"] not in _set(decision)):
                continue
            if real and c["decision"] == "play" and len(c["options"]) < 2:
                continue
            yield {**c, "match": self.id, "seat_index": s["seat"], "player": s["player"], "bracket": s["bracket"], "won": s["won"],
                   "notes": [n for n in self.notes if n["choice"] == c["n"]]}

    def replay(self):
        """The whole match step by step, or nothing when it has none. Unlike `choices` it SHOWS EVERY HAND AND LIBRARY, so use it to
        understand or judge a match, never to train a player on what its seat could not see.

        Each step is a frame of engine/docs/replay-format.md (turn, phase, kind, text, seat...) with the whole table filled in: `zones`
        and `players` are complete, and each card in a zone has its name and type. `step` is the number the app and the notes use."""
        rows = self._lib.rows("SELECT data FROM replays WHERE match_id=?", self.id)
        cards, zones, players, sky = {}, {}, {}, None
        for step, text in enumerate(gzip.decompress(rows[0]["data"]).decode().strip().split("\n")[1:] if rows else []):
            frame = json.loads(text)
            cards.update(frame.get("cards") or {})
            zones.update(frame.get("zones") or {})
            for seat, changed in (frame.get("players") or {}).items():
                players[seat] = {**players.get(seat, {}), **changed}
            sky = frame.get("day_night") or sky
            yield {**frame, "step": step, "day_night": sky, "players": {k: dict(v) for k, v in players.items()},
                   "zones": {k: [{**cards.get(c["id"], {}), **c} for c in v] for k, v in zones.items()}}


class Library:
    def __init__(self, path):
        self.con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        self.con.row_factory = sqlite3.Row

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.con.close()

    def rows(self, sql, *args):
        return [dict(r) for r in self.con.execute(sql, args)]

    def matches(self, split=None, source=None, kind=None, player=None, bracket=None, max_score=1, score=None, judged=False, noted=False, engine_revision=None,
                commander=None, without_commander=None, cut_off=False):
        """Matches in the order they were added. Every filter takes one value or several.

        max_score          highest score to accept: the person's, or else the judge's. Matches without one pass, unless `judged` is true
        score              exactly this score, or one of several: score=[1, 2] gives the matches with errors
        noted              only matches the person wrote notes about
        player, bracket    at least one seat has it
        commander          at least one seat plays it; `without_commander`: no seat does. Together they hold decks out of training
        cut_off            also games that hit the time limit or never ended. They have no winner

        The same game played twice (same decks, AIs and seed) is given once.
        """
        where, args = (["COALESCE(p.score,j.score,0)<=?"], [max_score]) if score is None else ([], [])

        def within(column, values):
            if values is not None:
                values = sorted(_set(values))
                where.append(f"{column} IN({','.join('?' * len(values))})")
                args.extend(values)
        within("COALESCE(p.score,j.score)", score)
        within("m.split", split)
        within("m.source", source)
        within("r.kind", kind)
        within("m.engine_revision", engine_revision)
        for column, values in (("player", player), ("bracket", bracket)):
            if values is not None:
                values = sorted(_set(values))
                where.append(f"EXISTS(SELECT 1 FROM seats s WHERE s.match_id=m.id AND s.{column} IN({','.join('?' * len(values))}))")
                args.extend(values)
        for values, no in ((commander, ""), (without_commander, "NOT ")):
            if values is not None:
                values = sorted(_set(values))
                where.append(f"{no}EXISTS(SELECT 1 FROM seats s, json_each(s.commander) c WHERE s.match_id=m.id AND c.value IN({','.join('?' * len(values))}))")
                args.extend(values)
        if judged:
            where.append("COALESCE(p.score,j.score) IS NOT NULL")
        if noted:
            where.append("EXISTS(SELECT 1 FROM notes n WHERE n.match_id=m.id)")
        if not cut_off:
            where.append("m.finished=1")
        where = where or ["1"]
        seen = set()
        for info in self.rows("SELECT m.*, COALESCE(p.score,j.score) score, j.score judge_score, p.score person_score, r.kind record_kind, r.steps, r.real_steps, r.mistakes FROM matches m"
                              " JOIN records r ON r.match_id=m.id LEFT JOIN judgements j ON j.match_id=m.id"
                              " LEFT JOIN reviews p ON p.match_id=m.id"
                              f" WHERE {' AND '.join(where)} ORDER BY m.rowid", *args):
            if info["fingerprint"] not in seen:
                seen.add(info["fingerprint"])
                info["unknown"], info["quality"] = json.loads(info["unknown"]), json.loads(info["quality"])
                yield Match(self, info)

    def deck(self, deck_hash):
        """The card list of a seat's `deck`: [{card, qty, commander}]."""
        return self.rows("SELECT card, qty, commander FROM deck_cards WHERE hash=? ORDER BY commander DESC, card", deck_hash)

    def card(self, name):
        """Cost, type and text of a card by its full name or its front face, or None."""
        return next(iter(self.rows("SELECT * FROM cards WHERE name=?1 OR front=?1 ORDER BY name=?1 DESC LIMIT 1", name)), None)


def _set(values):
    return {values} if isinstance(values, (str, int)) else set(values)


def main(path):
    with Library(path) as lib:
        for r in lib.rows("SELECT source, COUNT(*) n, SUM(finished) finished FROM matches GROUP BY source"):
            print(f"{r['source']}: {r['n']} matches, {r['finished']} finished")
        found = collections.defaultdict(collections.Counter)
        for m in lib.matches():
            found[m.info["split"]].update({"matches": 1, "steps": m.info["steps"], "real steps": m.info["real_steps"]})
        for split, counts in sorted(found.items()):
            print(f"{split}: " + ", ".join(f"{n} {k}" for k, n in counts.items()))


if __name__ == "__main__":
    main(*sys.argv[1:])
