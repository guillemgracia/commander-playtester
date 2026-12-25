"""The training database: every finished match of every source in one SQLite file, `matches.db`.

It is filled from what the app already keeps, by a loop that only reads: finished playtests, video games, the mage-bench
games, the engine's training records and the judge's reviews. Nothing else has to call it, and a pass that is cut off is
picked up by the next one. Playtests that are deleted in the app stay here. dataset/README.md describes the tables, and
dataset/load_matches.py reads them.
"""
import gzip
import hashlib
import json
import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import APIRouter
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from . import decks as dk, misplays
from .matches import unique

log = logging.getLogger("library")

VERSION = 3
REPLAYS = """
CREATE TABLE replays(              -- the whole match as nobody at the table saw it, with every hand and library. Never for training a player
  match_id TEXT PRIMARY KEY REFERENCES matches(id) ON DELETE CASCADE,
  frames INTEGER NOT NULL,
  data BLOB NOT NULL               -- gzipped text, engine/docs/replay-format.md
);
"""
MISPLAYS = """
CREATE TABLE misplays(             -- how each seat of a Forge playtest was played, by plain rules (misplays.py). Not the judge: that is about legality
  match_id TEXT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
  seat INTEGER NOT NULL,           -- -1 in the only row of a match whose record is too old to tell
  level INTEGER,                   -- 0 no sign of a mistake | 1 mistakes that may not have decided it | 2 its play probably cost it the match
  signs TEXT NOT NULL,             -- JSON: sign, turn, step of the replay, choice, text, cards, turns
  checks TEXT NOT NULL,            -- JSON: how often each sign was looked for, and how often the record couldn't tell
  rules TEXT NOT NULL,             -- version of the rules
  PRIMARY KEY(match_id, seat)
);
"""
SCHEMA = """
CREATE TABLE matches(
  id TEXT PRIMARY KEY,             -- forge:<game>-<seed>, forge-record:<key>, video:<id>, mage:<id>
  app_id TEXT NOT NULL,            -- how the app's Matches tab names it. Forge ids can be used again after a delete
  source TEXT NOT NULL,            -- forge | video | mage
  title TEXT,
  url TEXT,
  playtest TEXT,                   -- <run>-<seed> of the playtest it belongs to: same deck, AIs and kind of opponents
  played REAL,                     -- unix time, null when unknown
  added REAL NOT NULL,
  seed INTEGER,
  engine TEXT,                     -- Forge version
  engine_revision TEXT,            -- git commit of our engine; null before it was recorded
  seat_count INTEGER NOT NULL,
  first_seat INTEGER,              -- who took turn 1, null when unknown
  winner INTEGER,                  -- seat; null for a draw, a cut-off game or an unknown winner
  turns INTEGER,                   -- every player's turn counts
  finished INTEGER NOT NULL,       -- 0 when the game was cut off
  timed_out INTEGER NOT NULL DEFAULT 0,
  duration_s REAL,
  fingerprint TEXT NOT NULL,       -- same decks, AIs and seed: the same game played again
  split TEXT NOT NULL,             -- train | validation | test, from the fingerprint, so it never changes
  unknown TEXT NOT NULL,           -- JSON list of what the source could not see
  quality TEXT NOT NULL,           -- JSON with the source's own checks, for example the video verification
  note TEXT,
  stamp TEXT NOT NULL,             -- version of the source this was read from
  record_key TEXT                  -- the engine's name for the training record
);
CREATE INDEX matches_app ON matches(app_id);
CREATE INDEX matches_fingerprint ON matches(fingerprint);
CREATE TABLE decks(
  hash TEXT PRIMARY KEY,           -- of the card list, so every version of a deck is its own row
  name TEXT NOT NULL,
  source TEXT NOT NULL,            -- archidekt | text | edhrec | record
  source_id TEXT,
  owner TEXT,
  commander TEXT NOT NULL,         -- JSON list
  colors TEXT NOT NULL,            -- color identity, WUBRG order
  cards INTEGER NOT NULL
);
CREATE TABLE deck_cards(
  hash TEXT NOT NULL REFERENCES decks(hash) ON DELETE CASCADE,
  card TEXT NOT NULL,
  qty INTEGER NOT NULL,
  commander INTEGER NOT NULL,
  PRIMARY KEY(hash, card, commander)
) WITHOUT ROWID;
CREATE INDEX deck_cards_card ON deck_cards(card);
CREATE TABLE seats(
  match_id TEXT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
  seat INTEGER NOT NULL,           -- order around the table, not who starts: see matches.first_seat
  name TEXT NOT NULL,
  record_name TEXT NOT NULL,       -- how the training record names this seat
  player TEXT NOT NULL,            -- who chose: an AI id, an LLM's name or "human"
  player_kind TEXT NOT NULL,       -- ai | llm | human
  commander TEXT NOT NULL,         -- JSON list
  deck TEXT REFERENCES decks(hash),
  deck_url TEXT,
  bracket INTEGER,
  bracket_from TEXT NOT NULL,      -- person | source | estimated | unknown
  tested INTEGER NOT NULL DEFAULT 0,       -- the deck the playtest was about
  won INTEGER,                     -- null when the match has no result
  eliminated_turn INTEGER,
  own_turns INTEGER,
  mulligans INTEGER,
  commander_turn INTEGER,
  final_life INTEGER,
  ai_knows INTEGER,                -- percent of the deck that the AI is known to play well, when the game was set up
  ai_weak TEXT,                    -- JSON list of the cards it plays badly; null when nobody knows. ai_knows also counts cards Forge lacks
  ai_decisions INTEGER,            -- outside AIs only: decisions asked, and how many Forge had to make instead
  ai_fallbacks INTEGER,
  stats TEXT NOT NULL,             -- JSON with everything the source says about this seat
  PRIMARY KEY(match_id, seat)
);
CREATE INDEX seats_deck ON seats(deck);
CREATE TABLE records(              -- the plays, as gzipped text
  match_id TEXT PRIMARY KEY REFERENCES matches(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,              -- choices (engine/docs/decision-format.md) | plays (a video game's JSON)
  steps INTEGER NOT NULL,          -- choices or plays
  real_steps INTEGER NOT NULL,     -- choices with more than one option; for plays, those without doubts
  mistakes INTEGER NOT NULL,       -- steps the source itself marks as mistakes
  data BLOB NOT NULL
);
CREATE TABLE judgements(           -- no row: not judged yet
  match_id TEXT PRIMARY KEY REFERENCES matches(id) ON DELETE CASCADE,
  score INTEGER NOT NULL,          -- 0 good | 1 simple mistake | 2 the match is invalid
  model TEXT,
  created REAL NOT NULL,
  review TEXT NOT NULL             -- JSON
);
CREATE TABLE reviews(              -- what the person thinks of a match. It goes before the judge
  match_id TEXT PRIMARY KEY,       -- no foreign key: a match that is read again must not take the person's words with it
  score INTEGER NOT NULL,          -- same scale as the judge
  created REAL NOT NULL
);
CREATE TABLE notes(                -- the person's notes, about one moment or about the whole match
  id INTEGER PRIMARY KEY,
  match_id TEXT NOT NULL,
  kind TEXT NOT NULL,              -- bad | illegal | missed | good | other
  text TEXT NOT NULL,
  better TEXT NOT NULL,            -- what should have happened, in the person's words, or empty
  seat INTEGER,                    -- who it is about
  step INTEGER,                    -- frame of the replay; null for the whole match
  turn INTEGER,
  choice INTEGER,                  -- "n" of the recorded choice this moment shows, when it can be told
  moment TEXT NOT NULL,            -- JSON of that frame: phase, kind, text, cards, and the AI's own reason
  created REAL NOT NULL,
  changed REAL NOT NULL
);
CREATE INDEX notes_match ON notes(match_id);
CREATE TABLE cards(
  name TEXT PRIMARY KEY COLLATE NOCASE,
  front TEXT NOT NULL COLLATE NOCASE,      -- first face, which is how Forge names most two-faced cards
  mana TEXT, cmc REAL, type_line TEXT, text TEXT, colors TEXT, power TEXT, toughness TEXT, game_changer INTEGER
);
CREATE INDEX cards_front ON cards(front);
CREATE VIEW training AS            -- one row per match worth training on
  SELECT m.*, COALESCE(p.score, j.score) AS score, j.score AS judge_score, p.score AS person_score, r.kind AS record_kind, r.steps, r.real_steps, r.mistakes
  FROM matches m JOIN records r ON r.match_id=m.id LEFT JOIN judgements j ON j.match_id=m.id
    LEFT JOIN reviews p ON p.match_id=m.id
  WHERE m.finished=1 AND COALESCE(p.score, j.score, 0)<2
    AND NOT EXISTS(SELECT 1 FROM matches o JOIN records x ON x.match_id=o.id WHERE o.fingerprint=m.fingerprint AND o.rowid<m.rowid);
"""


def split_of(fingerprint):
    """One match in ten to test, one to validation. Decided by the match itself, so it is the same on every rebuild."""
    return {0: "test", 1: "validation"}.get(int(fingerprint[:8], 16) % 10, "train")


def digest(*parts):
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:16]


def lines(raw):
    return [json.loads(x) for x in gzip.decompress(raw).decode().split("\n") if x.strip()]


def count(choices):
    """(choices, those with a real alternative, those marked as mistakes)"""
    real = sum(len(c.get("options") or []) > 1 or c["decision"] in ("mulligan", "attack", "block") or c.get("choose_kind") == "amount"
               for c in choices)
    return len(choices), real, sum("mistake" in c for c in choices)


def first(names, steps):
    """The seat whose turn is turn 1. Steps are (turn, name of whose turn it is)."""
    name = next((who for turn, who in steps if turn == 1 and who in names), None)
    return names.index(name) if name else None


def starter(head, choices):
    return first([s["name"] for s in head["seats"]], ((c["state"].get("turn"), c["state"].get("active")) for c in choices))


def deck_name(dck):
    m = re.search(r"^Name=(.*)$", dck, re.M)
    return m[1].strip() if m else ""


def day(text):
    """Unix time of a date like 2026-12-01 or 20261201 inside a text."""
    m = re.search(r"(20\d\d)-?(\d\d)-?(\d\d)", text or "")
    try:
        return datetime(*map(int, m.groups()), tzinfo=timezone.utc).timestamp() if m else None
    except ValueError:
        return None


class Library:
    def __init__(self, app, matches, engine, path):
        self.app, self.matches, self.engine, self.path = app, matches, engine, str(path)
        self.lock, self.passing, self.wake = threading.RLock(), threading.Lock(), threading.Event()
        self.asked, self.error = set(), None
        self.con = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA foreign_keys=ON")
        have = self.con.execute("PRAGMA user_version").fetchone()[0]
        if have > VERSION:
            raise RuntimeError(f"{path} was written by a newer version of the app")
        if have < VERSION:      # version 1 had no replays, version 2 no misplays
            self.con.executescript(f"BEGIN;{'' if have else SCHEMA}{REPLAYS if have < 2 else ''}{MISPLAYS}PRAGMA user_version={VERSION};COMMIT;")

    def all(self, sql, *args):
        with self.lock:
            return [dict(r) for r in self.con.execute(sql, args)]

    def one(self, sql, *args):
        return next(iter(self.all(sql, *args)), None)

    # ----- writing

    def _insert(self, table, row, how="INSERT"):
        self.con.execute(f"{how} INTO {table}({','.join(row)}) VALUES({','.join('?' * len(row))})", list(row.values()))

    def _put(self, match, seats, record=None, decks=()):
        """Writes a match with everything that belongs to it, or nothing."""
        winner, decided = match["winner"], match["finished"]
        with self.lock:
            self.con.execute("BEGIN")
            try:
                old = self.con.execute("SELECT added FROM matches WHERE id=?", (match["id"],)).fetchone()
                self.con.execute("DELETE FROM matches WHERE id=?", (match["id"],))
                self._insert("matches", {"app_id": match["id"], "added": old["added"] if old else time.time(), "seat_count": len(seats),
                                         "split": split_of(match["fingerprint"]), "unknown": "[]", "quality": "{}", **match})
                for d in decks:
                    self._deck(d)
                for n, s in enumerate(seats):
                    won = None if not decided or (winner is None and match["source"] != "forge") else int(n == winner)
                    self._insert("seats", {"match_id": match["id"], "seat": n, "record_name": s["name"], "bracket_from": "unknown", "won": won,
                                           "stats": "{}", **s})
                if record:
                    self._record(match["id"], *record)
                self.con.execute("COMMIT")
            except BaseException:
                self.con.execute("ROLLBACK")
                raise

    def _record(self, match_id, kind, counts, raw):
        self._insert("records", {"match_id": match_id, "kind": kind, "steps": counts[0], "real_steps": counts[1], "mistakes": counts[2],
                                 "data": raw}, "INSERT OR REPLACE")
        self.con.execute("DELETE FROM misplays WHERE match_id=?", (match_id,))

    def _deck(self, d):
        if self.con.execute("SELECT 1 FROM decks WHERE hash=?", (d["hash"],)).fetchone():
            return
        commanders = [c for c in d["cards"] if c["commander"]]
        identity = {x for c in commanders for x in c.get("colors") or (self.app.card(c["name"]) or {}).get("colors") or ""}
        self._insert("decks", {"hash": d["hash"], "name": d["name"], "source": d["source"], "source_id": d.get("source_id"), "owner": d.get("owner"),
                               "commander": json.dumps([c["name"] for c in commanders], ensure_ascii=False),
                               "colors": "".join(x for x in "WUBRG" if x in identity), "cards": sum(c["qty"] for c in d["cards"])})
        for c in d["cards"]:
            self.con.execute("INSERT INTO deck_cards VALUES(?,?,?,?) ON CONFLICT DO UPDATE SET qty=qty+excluded.qty",
                             (d["hash"], c["name"], c["qty"], int(bool(c["commander"]))))

    # ----- one pass

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            self.sync()
            self.wake.wait(30)
            self.wake.clear()

    def sync(self):
        """Brings in whatever is new. Each part stands alone, so one that fails does not hold back the others."""
        with self.passing:
            problems = []
            for part in (self.playtests, self.replays, self.videos, self.mage, self.records, self.judge, self.cards, self.misplays):
                try:
                    part()
                except (httpx.HTTPError, dk.DeckError) as e:      # another service is away: the next pass tries again
                    log.info("%s: %s", part.__name__, e)
                except Exception as e:
                    log.exception("%s failed", part.__name__)
                    problems.append(f"{part.__name__}: {e}")
            self.error = "; ".join(problems) or None

    def playtests(self):
        known = {r["id"] for r in self.all("SELECT id FROM matches WHERE source='forge'")}
        for g in self.app.all("SELECT id, seed FROM games WHERE status='done' ORDER BY id"):
            if f"forge:{g['id']}-{g['seed']}" not in known:
                try:
                    self._playtest(g["id"])
                except (ValueError, KeyError, TypeError, AttributeError, IndexError):
                    log.exception("game %s can't be read", g["id"])
        for m in self.all("SELECT id, record_key FROM matches WHERE record_key IS NOT NULL AND NOT EXISTS(SELECT 1 FROM records WHERE match_id=id)"):
            raw = self.engine.record(m["record_key"])
            with self.lock:
                if raw:
                    head, *choices = lines(raw)
                    self._record(m["id"], "choices", count(choices), raw)
                    self.con.execute("UPDATE matches SET first_seat=? WHERE id=?", (starter(head, choices), m["id"]))
                    self.con.execute("DELETE FROM matches WHERE id=?", (f"forge-record:{m['record_key']}",))
                else:       # the engine no longer has it
                    self.con.execute("UPDATE matches SET record_key=NULL WHERE id=?", (m["id"],))

    def _playtest(self, game_id):
        g = self.app.one("SELECT g.*, r.created, r.note, r.id||'-'||r.seed run FROM games g JOIN runs r ON r.id=g.run_id WHERE g.id=?", game_id)
        if not g:
            return
        result, spec = json.loads(g["result"]), json.loads(g["seats"])
        stats, names, seats, decks = result.get("seats") or [], unique([s["name"] for s in spec]), [], []
        for n, s in enumerate(spec):
            row = self.app.one("SELECT * FROM decks WHERE id=?", s["deck_id"]) or {}
            cards, r = self.app.cards(s["snapshot"]), stats[n] if n < len(stats) else {}
            bracket = s.get("bracket") or row.get("my_bracket") or row.get("bracket") or dk.estimate_bracket(cards)
            origin = next((o for o, v in (("person", row.get("my_bracket")), ("source", row.get("bracket"))) if v == bracket), "estimated")
            decks.append({"hash": s["snapshot"], "name": s["name"], "source": row.get("source") or "text", "source_id": row.get("source_id"),
                          "owner": row.get("owner"), "cards": cards})
            seats.append({"name": names[n], "record_name": f"Seat{n + 1}", "player": s["ai"], "player_kind": "ai", "deck": s["snapshot"],
                          "commander": json.dumps([c["name"] for c in cards if c["commander"]], ensure_ascii=False),
                          "deck_url": f"https://archidekt.com/decks/{row['source_id']}" if row.get("source") == "archidekt" else None,
                          "bracket": bracket, "bracket_from": origin if bracket else "unknown", "tested": int(n == g["hero"]),
                          "ai_knows": s.get("ai_knows"), "ai_weak": None if s.get("ai_knows") is None else json.dumps(s["ai_weak"], ensure_ascii=False),
                          **{k: r.get(v) for k, v in (("eliminated_turn", "eliminated_turn"), ("own_turns", "own_turns"), ("mulligans", "mulligans"),
                             ("commander_turn", "commander_cast_turn"), ("final_life", "final_life"), ("ai_decisions", "ai_decisions"),
                             ("ai_fallbacks", "ai_fallbacks"))},
                          "stats": json.dumps(r, ensure_ascii=False)})
        replay = self.matches.replay_path(g)
        played = replay.stat().st_mtime if replay.exists() else g["created"]
        self._put({"id": f"forge:{g['id']}-{g['seed']}", "app_id": f"forge:{g['id']}", "source": "forge", "title": None, "url": None,
                   "playtest": g["run"], "played": played, "seed": g["seed"], "engine": result.get("forge_version"),
                   "engine_revision": result.get("engine_revision"), "winner": result.get("winner"),
                   "turns": result.get("turns"), "finished": int(not result.get("timed_out")), "timed_out": int(bool(result.get("timed_out"))),
                   "duration_s": result.get("duration_s"), "fingerprint": digest([s["dck"] for s in spec], [s["ai"] for s in spec], g["seed"]),
                   "note": g["note"], "stamp": str(g["seed"]), "record_key": result.get("record")}, seats, decks=decks)

    def replays(self):
        """The files that the app plays back, before a deleted playtest takes them along."""
        have = {p.name.removesuffix(".jsonl.gz"): p for p in self.matches.replays.glob("*.jsonl.gz")}
        for m in self.all("SELECT id FROM matches WHERE id LIKE 'forge:%' AND NOT EXISTS(SELECT 1 FROM replays WHERE match_id=id)"):
            path = have.get(m["id"].removeprefix("forge:"))
            try:
                if path:
                    raw = path.read_bytes()
                    with self.lock:
                        self._insert("replays", {"match_id": m["id"], "frames": len(lines(raw)) - 1, "data": raw})
            except (OSError, EOFError, ValueError) as e:
                if path not in self.asked:
                    log.warning("skipping replay %s: %r", path.name, e)
                    self.asked.add(path)

    def _files(self, source, files, stamp, read):
        """Reads new and changed files, and forgets the matches whose file is gone."""
        known = {r["id"]: r["stamp"] for r in self.all("SELECT id, stamp FROM matches WHERE source=?", source)}
        here = {f"{source}:{p.name.split('.')[0]}": p for p in files}
        for match_id, p in here.items():
            try:
                mark = stamp(p)
                if known.get(match_id) != mark:
                    read(match_id, p, mark)
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
                log.warning("skipping %s: %r", p.name, e)
        with self.lock:
            for match_id in set(known) - set(here):
                self.con.execute("DELETE FROM matches WHERE id=?", (match_id,))

    def videos(self):
        self._files("video", self.matches.videos.glob("*.json"), lambda p: str(p.stat().st_mtime_ns), self._video)

    def _video(self, match_id, path, stamp):
        raw = path.read_bytes()
        g = json.loads(raw)
        src, players, plays = g["tags"]["source"], g["tags"]["decks"], g["plays"]
        names = [p["player"] for p in players]
        out, life = {e["seat"]: e["turn"] for e in g.get("eliminated") or []}, {}
        for p in plays:
            life.update({x["seat"]: x["life"] for x in p.get("life") or []})
        seats = [{"name": p["player"], "player": "human", "player_kind": "human", "commander": json.dumps(p["commander"], ensure_ascii=False),
                  "deck_url": p.get("decklist"), "bracket": p.get("bracket"),
                  "bracket_from": {"creator": "source", "estimated minimum": "estimated"}.get(p.get("bracket_from"), "unknown") if p.get("bracket") else "unknown",
                  "eliminated_turn": out.get(p["player"]), "final_life": life.get(p["player"])} for p in players]
        doubts = sum(not p.get("sure", True) or bool(p.get("issues")) for p in plays)
        self._put({"id": match_id, "source": "video", "title": src.get("title"), "url": src.get("url"), "played": day(src.get("published")),
                   "first_seat": first(names, ((p["turn"], p["seat"]) for p in plays)), "winner": names.index(g["winner"]) if g.get("winner") in names else None, "turns": g.get("turns"), "finished": 1,
                   "fingerprint": digest(match_id), "unknown": json.dumps(["hand", "library", "options"]),
                   "quality": json.dumps({"check": g.get("check"), "made": g.get("made"), "prompts": g.get("prompts"), "channel": src.get("channel"), "doubtful": doubts}, ensure_ascii=False),
                   "stamp": stamp}, seats, ("plays", (len(plays), len(plays) - doubts, 0), gzip.compress(raw, mtime=0)))

    def mage(self):
        # by size, because every new image gives the files a new date
        self._files("mage", self.matches.library.glob("*.jsonl.gz"), lambda p: str(p.stat().st_size), self._mage)

    def _mage(self, match_id, path, stamp):
        raw = path.read_bytes()
        head, *choices = lines(raw)
        names = [s["name"] for s in head["seats"]]
        last = {p["name"]: p.get("life") for p in choices[-1]["state"]["players"]} if choices else {}
        seats = [{"name": s["name"], "player": s["player"], "player_kind": "llm", "commander": json.dumps(s.get("commander") or [], ensure_ascii=False),
                  "final_life": last.get(s["name"]), "stats": json.dumps({"deck": s["deck"]} if s.get("deck") else {})} for s in head["seats"]]
        self._put({"id": match_id, "source": "mage", "title": None, "url": head.get("source_url"), "played": day(head["id"]),
                   "first_seat": starter(head, choices), "winner": names.index(head["winner"]) if head.get("winner") in names else None, "turns": head.get("turns"),
                   "finished": int(bool(head.get("finished"))), "fingerprint": digest(head["id"]), "unknown": json.dumps(["exile", "decklist", "library_order"]),
                   "stamp": stamp}, seats, ("choices", count(choices), raw))

    # ----- records of games played before a result named its record

    def records(self):
        if self.app.one("SELECT 1 FROM games WHERE status='sent'"):
            return              # a record without a match may belong to a game that is about to arrive
        known = {r["record_key"] for r in self.all("SELECT record_key FROM matches WHERE record_key IS NOT NULL")}
        for r in self.engine.records():
            if r["key"] in known:
                continue
            raw = self.engine.record(r["key"])
            try:
                head, *choices = lines(raw or b"")
                match_id = self._owner(head, choices)
                if match_id:
                    with self.lock:
                        self.con.execute("UPDATE matches SET record_key=?, first_seat=? WHERE id=?", (r["key"], starter(head, choices), match_id))
                        self._record(match_id, "choices", count(choices), raw)
                else:
                    self._stray(r, head, choices, raw)
            except (OSError, EOFError, ValueError, KeyError, TypeError, AttributeError) as e:
                if r["key"] not in self.asked:
                    log.warning("skipping record %s: %r", r["key"], e)
                    self.asked.add(r["key"])

    def _owner(self, head, choices):
        """The playtest a record belongs to: the same decks, winner and turns, and the spells that its log says were cast."""
        names = [s["name"] for s in head["seats"]]
        winner = names.index(head["winner"]) if head.get("winner") else None
        cast = Counter()
        for c in choices:
            if c["decision"] == "play" and c.get("chosen"):
                o = next((o for o in c["options"] if o["id"] == c["chosen"]), {})
                if o.get("kind") == "spell":
                    cast[(names.index(c["seat"]), o["card"])] += 1
        best = (0.6, None)
        for m in self.all("SELECT id, app_id FROM matches WHERE id LIKE 'forge:%' AND record_key IS NULL AND winner IS ? AND turns=?"
                          " AND finished=?", winner, head["turns"], int(head["finished"])):
            g = self.app.one("SELECT seats, result FROM games WHERE id=? AND ('forge:'||id||'-'||seed)=?", int(m["app_id"][6:]), m["id"])
            if not g or [deck_name(s["dck"]) for s in json.loads(g["seats"])] != [s.get("deck") for s in head["seats"]]:
                continue
            logged = Counter((n, card) for n, s in enumerate(json.loads(g["result"])["seats"]) for _, card in s.get("casts") or [])
            total = max(sum(cast.values()), sum(logged.values()))
            alike = sum((cast & logged).values()) / total if total else 1
            if alike > best[0]:
                best = (alike, m["id"])
        return best[1]

    def _stray(self, r, head, choices, raw):
        """A recorded game whose playtest was deleted: the plays are still good, but nobody knows its brackets."""
        names, seats, decks = [s["name"] for s in head["seats"]], [], []
        for s in head["seats"]:
            cards = [{"name": n, "qty": 1, "commander": True} for n in s.get("commander") or []]
            cards += [{"name": n, "qty": q, "commander": False} for n, q in (s.get("decklist") or {}).items()]
            decks.append({"hash": dk.snapshot_hash(cards), "name": s.get("deck") or "", "source": "record", "cards": cards})
            seats.append({"name": s["name"], "player": s.get("ai") or s["player"], "player_kind": "ai", "deck": decks[-1]["hash"],
                          "commander": json.dumps(s.get("commander") or [], ensure_ascii=False)})
        for s, n in zip(seats, unique([d["name"] or s["name"] for d, s in zip(decks, seats)])):
            s["record_name"], s["name"] = s["name"], n
        self._put({"id": f"forge-record:{r['key']}", "source": "forge", "title": None, "url": None, "played": r["time"],
                   "first_seat": starter(head, choices), "winner": names.index(head["winner"]) if head.get("winner") else None, "turns": head["turns"], "finished": int(head["finished"]),
                   "fingerprint": digest(r["key"]), "note": "The playtest is no longer in the app", "stamp": r["key"], "record_key": r["key"]},
                  seats, ("choices", count(choices), raw), decks)

    # ----- the judge

    def judge(self):
        """Copies the scores of matches the app still has."""
        columns = [r["name"] for r in self.app.all("SELECT name FROM pragma_table_info('judgements')")]
        if not columns:
            return
        if self.one("SELECT 1 FROM judgements WHERE model IS NULL OR model NOT LIKE 'rules %'"):       # an AI gave them, before the judge had rules
            with self.lock:
                self.con.executescript("""BEGIN;
                    CREATE TABLE IF NOT EXISTS judgements_ai AS SELECT * FROM judgements WHERE 0;
                    INSERT INTO judgements_ai SELECT * FROM judgements WHERE model IS NULL OR model NOT LIKE 'rules %';
                    DELETE FROM judgements WHERE model IS NULL OR model NOT LIKE 'rules %';
                    COMMIT;""")
        have = {r["match_id"]: r["created"] for r in self.all("SELECT match_id, created FROM judgements")}
        for m in self.app.all("SELECT * FROM judgements"):
            ours, since = m["match_id"], 0
            if ours.startswith("forge:"):       # a game's id can be used again, so an older review is about another game
                g = self.app.one("SELECT g.id, g.seed, r.created FROM games g JOIN runs r ON r.id=g.run_id WHERE g.id=?", int(ours[6:]))
                if not g:
                    continue
                ours, since = f"forge:{g['id']}-{g['seed']}", g["created"]
            elif ours.startswith("video:"):
                row = self.one("SELECT stamp FROM matches WHERE id=?", ours)
                since = int(row["stamp"]) / 1e9 if row else 0
            if have.get(ours) == m["created"] or m["created"] < since or not self.one("SELECT 1 FROM matches WHERE id=?", ours):
                continue
            review = json.loads(m["review"])
            score = m.get("score", review.get("score"))
            if score in (0, 1, 2):
                with self.lock:
                    self._insert("judgements", {"match_id": ours, "score": score, "model": m["model"], "created": m["created"],
                                                "review": m["review"]}, "INSERT OR REPLACE")

    # ----- the cards that models need to know

    def cards(self):
        names = {r["card"] for r in self.all("SELECT DISTINCT card FROM deck_cards WHERE NOT EXISTS(SELECT 1 FROM cards WHERE name=card OR front=card)")}
        self._learn(names)
        missing = sorted(n for n in names if n not in self.asked and not self.app.card(n))[:45]
        if missing:             # a few each pass, to go easy on the card service
            self.matches.look_up(missing)
            self.asked.update(missing)
            self._learn(missing)
            self.wake.set()

    def _learn(self, names):
        rows = []
        for n in names:
            i = self.app.card(n)
            if i and i.get("type_line"):
                rows.append((i["name"], i["name"].split(" // ")[0], i.get("mana"), i.get("cmc"), i["type_line"], i.get("text"), i.get("colors"),
                             i.get("power"), i.get("toughness"), int(bool(i.get("game_changer")))))
        with self.lock:
            self.con.executemany("INSERT OR REPLACE INTO cards VALUES(?,?,?,?,?,?,?,?,?,?)", rows)

    # ----- how well the AI played

    def misplays(self):
        """Looks for signs of bad play in every recorded playtest, and again when the rules change."""
        for m in self.all("SELECT id FROM matches WHERE source='forge' AND EXISTS(SELECT 1 FROM records WHERE match_id=id AND kind='choices')"
                          " AND NOT EXISTS(SELECT 1 FROM misplays WHERE match_id=id AND rules=?)", misplays.RULES):
            unknown = set()

            def text_of(name):
                row = self.one("SELECT text FROM cards WHERE name=?1 OR front=?1 ORDER BY name=?1 DESC LIMIT 1", name)
                if not row and name not in self.asked and self.one("SELECT 1 FROM deck_cards WHERE card=?1 OR card LIKE ?1||' // %' LIMIT 1", name):
                    unknown.add(name)
                return row and row["text"]
            try:
                found = misplays.read(lines(self.one("SELECT data FROM records WHERE match_id=?", m["id"])["data"]), text_of)
            except (OSError, EOFError, ValueError, KeyError, TypeError, AttributeError, IndexError):
                log.exception("how %s was played can't be read", m["id"])
                found = []
            if unknown:         # the cards are still being looked up: the next pass tries again
                continue
            with self.lock:
                self.con.execute("BEGIN")
                self.con.execute("DELETE FROM misplays WHERE match_id=?", (m["id"],))
                for s in found or [{"seat": -1, "level": None, "signs": [], "checks": []}]:
                    self._insert("misplays", {"match_id": m["id"], "seat": s["seat"], "level": s["level"], "signs": json.dumps(s["signs"], ensure_ascii=False),
                                              "checks": json.dumps(s["checks"]), "rules": misplays.RULES})
                self.con.execute("COMMIT")

    def levels(self):
        """How the AI played the tested deck, by the app's id and seed of the game. Games that can't be told are left out."""
        return {r["match_id"]: r["level"] for r in self.all("SELECT p.match_id, p.level FROM misplays p JOIN seats s ON s.match_id=p.match_id AND s.seat=p.seat"
                                                            " WHERE s.tested=1 AND p.level IS NOT NULL")}

    def played(self, match_id):
        """The signs in one match: {"seats": [...]}, or why there is nothing to show in "reason"."""
        rows = self.all("SELECT seat, level, signs, checks FROM misplays WHERE match_id=? ORDER BY seat", match_id)
        if not rows:
            return {"seats": [], "reason": "waiting" if match_id.startswith("forge:") and self.one("SELECT 1 FROM records WHERE match_id=?", match_id) else "no record"}
        if rows[0]["seat"] < 0:
            return {"seats": [], "reason": "old record"}
        return {"seats": [{**r, "signs": json.loads(r["signs"]), "checks": json.loads(r["checks"])} for r in rows], "reason": None}

    # ----- for the page

    def view(self):
        sources = self.all("SELECT m.source, COUNT(*) matches, SUM(r.match_id IS NOT NULL) recorded, COALESCE(SUM(r.steps),0) steps,"
                           " COALESCE(SUM(r.real_steps),0) real_steps, SUM(j.score IS NOT NULL) judged,"
                           " SUM(EXISTS(SELECT 1 FROM replays p WHERE p.match_id=m.id)) replays FROM matches m"
                           " LEFT JOIN records r ON r.match_id=m.id LEFT JOIN judgements j ON j.match_id=m.id GROUP BY m.source")
        return {"sources": sources, "error": self.error,
                "decks": self.one("SELECT COUNT(*) n FROM decks")["n"], "cards": self.one("SELECT COUNT(*) n FROM cards")["n"],
                "splits": {r["split"]: r["n"] for r in self.all("SELECT split, COUNT(*) n FROM training GROUP BY split")},
                "scores": {r["score"]: r["n"] for r in self.all(
                    "SELECT COALESCE(p.score, j.score) score, COUNT(*) n FROM matches m LEFT JOIN reviews p ON p.match_id=m.id"
                    " LEFT JOIN judgements j ON j.match_id=m.id WHERE COALESCE(p.score, j.score) IS NOT NULL GROUP BY 1")},
                "reviewed": self.one("SELECT COUNT(*) n FROM matches WHERE id IN(SELECT match_id FROM reviews UNION SELECT match_id FROM notes)")["n"],
                "notes": self.one("SELECT COUNT(*) n FROM notes")["n"],
                "brackets": {r["bracket"]: r["n"] for r in self.all("SELECT bracket, COUNT(*) n FROM seats WHERE bracket IS NOT NULL GROUP BY bracket")},
                "timed_out": self.one("SELECT COUNT(*) n FROM matches WHERE timed_out=1")["n"], "bytes": self.one("SELECT page_count*page_size n FROM pragma_page_count, pragma_page_size")["n"]}

    def copy(self):
        """A complete copy in one file, taken while the app keeps writing."""
        fd, path = tempfile.mkstemp(suffix=".db", dir=Path(self.path).parent)
        os.close(fd)
        try:
            source, target = sqlite3.connect(self.path), sqlite3.connect(path)
            try:
                source.backup(target)
                target.execute("PRAGMA journal_mode=DELETE")
            finally:
                source.close()
                target.close()
        except BaseException:
            os.unlink(path)
            raise
        return path


def routes(library):
    router = APIRouter(prefix="/api/library")

    @router.get("")
    def view():
        return library.view()

    @router.get("/played/{app_id}")
    def played(app_id: str):
        source, _, key = app_id.partition(":")
        g = library.app.one("SELECT seed FROM games WHERE id=? AND status='done'", int(key)) if source == "forge" and key.isdigit() and len(key) < 19 else None
        return library.played(f"{app_id}-{g['seed']}" if g else app_id)

    @router.get("/matches.db")
    def download():
        path = library.copy()
        return FileResponse(path, media_type="application/vnd.sqlite3", filename=f"matches-{time.strftime('%Y-%m-%d')}.db",
                            background=BackgroundTask(os.unlink, path))
    return router
