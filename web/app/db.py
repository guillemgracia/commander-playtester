"""SQLite storage. One connection guarded by a lock: this is a single-user app."""
import json
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS decks(
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,            -- archidekt | text | edhrec
  source_id TEXT,
  kind TEXT NOT NULL,              -- mine | other | edhrec
  name TEXT NOT NULL,
  owner TEXT,
  art TEXT,
  bracket INTEGER,
  source_updated TEXT,
  snapshot TEXT NOT NULL,          -- current card list
  archived INTEGER NOT NULL DEFAULT 0,
  theorycrafted INTEGER NOT NULL DEFAULT 0,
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
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""


class DB:
    def __init__(self, path):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.lock = threading.RLock()
        self.con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA foreign_keys=ON")
        self.con.executescript(SCHEMA)
        if "theorycrafted" not in [r["name"] for r in self.con.execute("PRAGMA table_info(decks)")]:
            self.con.execute("ALTER TABLE decks ADD COLUMN theorycrafted INTEGER NOT NULL DEFAULT 0")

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

    def save_deck(self, deck, kind):
        """Insert or update a deck from an importer. Returns its id."""
        now = time.time()
        with self.lock:
            self.run("INSERT OR IGNORE INTO snapshots VALUES(?,?,?)",
                     deck["hash"], json.dumps(deck["cards"]), now)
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
