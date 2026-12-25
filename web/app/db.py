"""SQLite storage. One connection guarded by a lock: this is a single-user app."""
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS decks(
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,            -- archidekt | text | edhrec
  source_id TEXT,
  kind TEXT NOT NULL,              -- mine | other | edhrec | pool (drawn as a random opponent, not listed)
  name TEXT NOT NULL,
  owner TEXT,
  art TEXT,
  bracket INTEGER,
  source_updated TEXT,
  snapshot TEXT NOT NULL,          -- current card list
  archived INTEGER NOT NULL DEFAULT 0,
  theorycrafted INTEGER NOT NULL DEFAULT 0,
  my_bracket INTEGER,              -- set in this app, goes before the one from the source
  UNIQUE(source, source_id)
);
CREATE TABLE IF NOT EXISTS snapshots(
  hash TEXT PRIMARY KEY,
  cards TEXT NOT NULL,
  created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS deck_versions(
  deck_id INTEGER NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
  hash TEXT NOT NULL,
  created REAL NOT NULL,
  PRIMARY KEY(deck_id, hash)
);
CREATE TABLE IF NOT EXISTS runs(
  id INTEGER PRIMARY KEY,
  deck_id INTEGER NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
  snapshot TEXT NOT NULL,
  created REAL NOT NULL,
  games INTEGER NOT NULL,
  ai TEXT NOT NULL,
  opponent_ai TEXT NOT NULL,
  opponents TEXT NOT NULL,
  seed INTEGER NOT NULL,
  substitute INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL,            -- preparing | running | done | stopped | failed
  note TEXT
);
CREATE TABLE IF NOT EXISTS games(
  id INTEGER PRIMARY KEY,
  run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  idx INTEGER NOT NULL,
  seed INTEGER NOT NULL,
  hero INTEGER NOT NULL,           -- seat of the tested deck
  seats TEXT NOT NULL,             -- [{deck_id,name,snapshot,ai,dck}]
  status TEXT NOT NULL,            -- waiting | sent | done | failed | stopped
  result TEXT,
  error TEXT,
  log TEXT
);
CREATE INDEX IF NOT EXISTS games_run ON games(run_id);
CREATE INDEX IF NOT EXISTS games_status ON games(status);
CREATE TABLE IF NOT EXISTS cards(    -- what is known about each card, by name
  name TEXT PRIMARY KEY COLLATE NOCASE,
  front TEXT NOT NULL COLLATE NOCASE,
  info TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS cards_front ON cards(front);
CREATE TABLE IF NOT EXISTS owned(    -- one collection per Archidekt user
  name TEXT NOT NULL COLLATE NOCASE,
  user TEXT NOT NULL COLLATE NOCASE,
  qty INTEGER NOT NULL,
  PRIMARY KEY(name, user)
);
CREATE VIEW IF NOT EXISTS collection AS SELECT name, SUM(qty) AS qty FROM owned GROUP BY name;
CREATE TABLE IF NOT EXISTS suggestions(
  id INTEGER PRIMARY KEY,
  deck_id INTEGER NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
  add_card TEXT,
  cut_card TEXT,
  reason TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open',   -- open | accepted | dismissed
  created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages(     -- append-only: the agent's history must not be edited
  id INTEGER PRIMARY KEY,
  deck_id INTEGER NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
  chat INTEGER NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_deck ON messages(deck_id, chat);
CREATE TABLE IF NOT EXISTS videos(       -- transcripts of recorded games, see videos.py
  id TEXT PRIMARY KEY,             -- YouTube's id, or upload-<hash>
  title TEXT NOT NULL,
  channel TEXT NOT NULL,
  published TEXT NOT NULL,
  description TEXT NOT NULL,
  url TEXT,
  manual INTEGER NOT NULL,         -- added by the person
  added REAL NOT NULL,
  status TEXT NOT NULL,            -- aside | listed | waiting | working | verified | review | skipped | failed | removed
  note TEXT,
  uploaded INTEGER NOT NULL DEFAULT 0,
  source TEXT,                     -- the channel in the settings that lists it
  place INTEGER,                   -- order within that channel, higher is newer
  seconds INTEGER,
  by_hand INTEGER NOT NULL DEFAULT 0,    -- the person chose or left out this video of a channel
  detailed INTEGER NOT NULL DEFAULT 0,   -- its description was asked for, which costs a credit
  score INTEGER,                   -- the judge's, when the game was read
  empty TEXT,                      -- the transcript services that found nothing, separated by spaces
  again TEXT,                      -- the second, careful reading of a game that did not pass: asked | done
  refuted REAL                     -- an AI said that it is no Commander game, and from this time on another one may say so too
);
CREATE TABLE IF NOT EXISTS requests(     -- what the app asked its AI models
  day INTEGER NOT NULL,            -- when it ends: Google's free quota renews then
  rule TEXT NOT NULL,              -- the name that the gateway was asked for, or the vendor
  model TEXT NOT NULL,             -- the one that answered, empty when none did
  answered INTEGER NOT NULL DEFAULT 0,
  failed INTEGER NOT NULL DEFAULT 0,     -- an error came back
  silent INTEGER NOT NULL DEFAULT 0,     -- no answer in time, or it broke off
  PRIMARY KEY(day, rule, model)
);
CREATE TABLE IF NOT EXISTS prompts(      -- every version of the prompts that read transcripts, see prompts.py. A text never changes
  kind TEXT NOT NULL,              -- synthesis | reconstruction | correction
  name TEXT NOT NULL,              -- v1, v2... from the repository, own 1, own 2... from the person
  text TEXT NOT NULL,
  note TEXT NOT NULL,              -- what it changes
  created REAL NOT NULL,
  PRIMARY KEY(kind, name)
);
CREATE TABLE IF NOT EXISTS readings(     -- how each reading of a game ended, to compare prompts. A game that is read again gets another row
  id INTEGER PRIMARY KEY,
  video TEXT NOT NULL,
  kind TEXT NOT NULL,              -- synthesis | reconstruction | correction, the prompt that did most of it
  prompt TEXT NOT NULL,            -- its version
  prompts TEXT NOT NULL,           -- all versions that took part, by kind
  model TEXT NOT NULL,
  plays INTEGER NOT NULL,
  lands INTEGER NOT NULL,
  turns INTEGER NOT NULL,
  empty INTEGER NOT NULL,          -- turns without a play
  passed INTEGER NOT NULL,
  created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS channels(     -- how far each YouTube channel is listed
  name TEXT PRIMARY KEY,           -- as written in the settings
  listed INTEGER NOT NULL DEFAULT 0,     -- 1: back to its first video
  service TEXT,                    -- while it is being listed: who does it, and that service's mark for the next page
  token TEXT,
  checked REAL NOT NULL DEFAULT 0, -- last look for new videos
  error TEXT
);
CREATE TABLE IF NOT EXISTS judgements(   -- the score of a match against the rules, see judge.py
  match_id TEXT PRIMARY KEY,
  stamp TEXT NOT NULL,             -- of the rules it was checked with
  score INTEGER NOT NULL,          -- 0 good | 1 simple mistake | 2 invalid
  model TEXT NOT NULL,
  created REAL NOT NULL,
  review TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""


class DB:
    def __init__(self, path):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.lock = threading.RLock()
        self.con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=NORMAL")     # safe with WAL: a power cut can undo the last writes, not damage the file
        self.con.execute("PRAGMA foreign_keys=ON")
        old = self.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='collection'")
        if old:         # up to 2026-12 there was a single collection
            self.con.execute("ALTER TABLE collection RENAME TO collection_before")
        self.con.executescript(SCHEMA)
        columns = [r["name"] for r in self.con.execute("PRAGMA table_info(decks)")]
        if "theorycrafted" not in columns:
            self.con.execute("ALTER TABLE decks ADD COLUMN theorycrafted INTEGER NOT NULL DEFAULT 0")
        if "my_bracket" not in columns:
            self.con.execute("ALTER TABLE decks ADD COLUMN my_bracket INTEGER")
        columns = [r["name"] for r in self.con.execute("PRAGMA table_info(videos)")]
        for name, kind in {"source": "TEXT", "place": "INTEGER", "seconds": "INTEGER", "by_hand": "INTEGER NOT NULL DEFAULT 0",
                           "detailed": "INTEGER NOT NULL DEFAULT 0", "score": "INTEGER", "empty": "TEXT", "again": "TEXT", "refuted": "REAL"}.items():
            if name not in columns: self.con.execute(f"ALTER TABLE videos ADD COLUMN {name} {kind}")
        if self.one("SELECT 1 FROM sqlite_master WHERE name='collection_before'"):
            if self.get_setting("username"):
                self.run("INSERT OR IGNORE INTO owned SELECT name, ?, qty FROM collection_before", self.get_setting("username"))
            self.con.execute("DROP TABLE collection_before")
        if not self.get_setting("pool_split"):      # until 2026-12 random opponents were listed like added decks
            self.run("UPDATE decks SET kind='pool' WHERE kind='edhrec' AND id IN (SELECT json_extract(s.value,'$.deck_id')"
                     " FROM games g JOIN runs r ON r.id=g.run_id, json_each(g.seats) s WHERE json_extract(r.opponents,'$.mode')='random')")
            self.set_setting("pool_split", True)

    @contextmanager
    def together(self):
        """Everything written inside is kept, or none of it. Also much faster than many separate writes."""
        with self.lock:
            if self.con.in_transaction:     # part of a larger one
                yield
                return
            self.con.execute("BEGIN")
            try:
                yield
            except BaseException:
                self.con.execute("ROLLBACK")
                raise
            self.con.execute("COMMIT")

    def all(self, sql, *args):
        with self.lock:
            return [dict(r) for r in self.con.execute(sql, args)]

    def one(self, sql, *args):
        with self.lock:
            row = self.con.execute(sql, args).fetchone()
            return dict(row) if row else None

    def run(self, sql, *args):
        with self.lock:
            return self.con.execute(sql, args).lastrowid

    def get_setting(self, key, default=None):
        row = self.one("SELECT value FROM settings WHERE key=?", key)
        return json.loads(row["value"]) if row else default

    def set_setting(self, key, value):
        self.run("INSERT OR REPLACE INTO settings VALUES(?,?)", key, json.dumps(value))

    def cards(self, snapshot):
        return json.loads(self.one("SELECT cards FROM snapshots WHERE hash=?", snapshot)["cards"])

    def save_cards(self, infos):
        with self.together():
            self.con.executemany("INSERT OR REPLACE INTO cards VALUES(?,?,?)",
                                 [(i["name"], i["name"].split(" // ")[0], json.dumps(i)) for i in infos])

    def card(self, name):
        row = self.one("SELECT info FROM cards WHERE name=?1 OR front=?1 ORDER BY name=?1 DESC LIMIT 1", name) or \
            self.one("SELECT info FROM cards WHERE name!=front AND substr(name, -length(?1) - 4)=' // '||?1 LIMIT 1", name)       # the other side of a card
        return json.loads(row["info"]) if row else None

    def owned(self, name):
        """Copies in the collection, or None before the first collection sync."""
        if not self.one("SELECT 1 FROM collection LIMIT 1"):
            return None
        row = self.one("SELECT SUM(qty) n FROM collection WHERE name=?1 OR name IN"
                       " (SELECT name FROM cards WHERE front=?1)", name)
        return row["n"] or 0

    def owners(self, name):
        """Whose collections hold a card: [{user, qty}]."""
        return self.all("SELECT user, SUM(qty) qty FROM owned WHERE name=?1 OR name IN"
                        " (SELECT name FROM cards WHERE front=?1) GROUP BY user HAVING SUM(qty)>0 ORDER BY user", name)

    def save_deck(self, deck, kind):
        """Insert or update a deck from an importer. Returns its id."""
        now = time.time()
        with self.together():
            # same hash means same cards, but categories and prices may have changed
            self.run("INSERT INTO snapshots VALUES(?,?,?) ON CONFLICT(hash) DO UPDATE SET cards=excluded.cards",
                     deck["hash"], json.dumps(deck["cards"]), now)
            self.save_cards(deck.get("infos", []))
            old = self.one("SELECT id, kind FROM decks WHERE source=? AND source_id=?",
                           deck["source"], deck["source_id"])
            values = (deck["name"], deck.get("owner"), deck.get("art"), deck.get("bracket"),
                      deck.get("updated"), deck["hash"], int(deck.get("theorycrafted", False)))
            if old:
                deck_id = old["id"]
                self.run("UPDATE decks SET name=?,owner=?,art=?,bracket=?,source_updated=?,snapshot=?,theorycrafted=?,"
                         "archived=0,kind=? WHERE id=?", *values, kind, deck_id)
            else:
                deck_id = self.run(
                    "INSERT INTO decks(name,owner,art,bracket,source_updated,snapshot,theorycrafted,source,source_id,kind)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)", *values, deck["source"], deck["source_id"], kind)
            self.run("INSERT OR IGNORE INTO deck_versions VALUES(?,?,?)", deck_id, deck["hash"], now)
            return deck_id
