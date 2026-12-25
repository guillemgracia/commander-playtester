"""Mirrors the decks and collections of the chosen Archidekt users: daily, and on demand.

The setting "users" holds them in order. The one named by the setting "username" is the person using the app: those
decks are "mine", the ones of other users are "other".
  name, id      as on Archidekt
  collection    whether the collection is read
  follow        whether decks that appear later are picked by themselves
  picks, seen   ids of the decks to mirror, and of every deck ever listed
"""
import datetime as dt
import logging
import threading
import time

from . import decks as dk, stack

log = logging.getLogger("sync")
STALE = 43200       # a whole collection takes minutes to read
RETRIES = (300, 1800, 7200)


def new_user(name, user_id=None, mine=False):
    return {"name": name, "id": user_id, "collection": mine, "follow": mine, "picks": [], "seen": [],
            "collected": None, "error": None, "collection_error": None}


class Sync:
    def __init__(self, db, hour=4, given=""):
        self.db, self.hour, self.given = db, hour, stack.words(given)      # given: users the stack names
        self.lock, self.reading, self.editing = threading.Lock(), threading.Lock(), threading.RLock()
        self.again, self.failures, self.failed = False, 0, {}       # failed: user -> when their collection last could not be read
        self.state = {"running": False, "error": None, "finished": db.get_setting("last_sync")}
        self.collection = {"running": False, "user": None, "error": None, "done": 0, "total": 0}

    # ----- the users

    def users(self):
        users = self.db.get_setting("users")
        if users is None:       # until 2026-12 there was one user
            name = self.db.get_setting("username")
            users = [new_user(name, self.db.get_setting("user_id"), True)] if name else []
            for u in users:
                u["collected"] = self.db.get_setting("last_collection")
        return users

    def user(self, name):
        return next((u for u in self.users() if u["name"].lower() == name.lower()), None)

    def is_me(self, name):
        return name.lower() == (self.db.get_setting("username") or "").lower()

    def edit(self, name, change):
        """Runs change(user) on the stored user. Nothing happens if it was removed meanwhile."""
        with self.editing:
            users = self.users()
            for u in users:
                if u["name"].lower() == name.lower():
                    change(u)
            self.db.set_setting("users", users)

    def add_user(self, text):
        """Adds the user behind a name or link. The first one is the person using the app."""
        found = dk.archidekt_user(text)
        with self.editing:
            if self.user(found["name"]):
                raise dk.DeckError(f"{found['name']} is already in the list")
            mine = not self.db.get_setting("username")
            if mine:
                self.db.set_setting("username", found["name"])
            u = new_user(found["name"], found["id"], mine)
            # decks added by link before
            u["picks"] = [d["source_id"] for d in self.db.all(
                "SELECT source_id FROM decks WHERE source='archidekt' AND archived=0 AND owner=? COLLATE NOCASE", found["name"])]
            if mine:
                self.db.run("UPDATE decks SET kind='mine' WHERE source='archidekt' AND archived=0 AND owner=? COLLATE NOCASE", found["name"])
            self.link(u["picks"])
            self.db.set_setting("users", [x for x in self.users() if x["name"].lower() != found["name"].lower()] + [u])
        return u

    def in_stack(self, name):
        return name.lower() in (n.lower() for n in self.given)

    def add_given(self):
        for name in self.given:
            if self.user(name): continue
            try: self.add_user(name)
            except dk.DeckError as e: log.warning("%s from ARCHIDEKT_USERS was not added: %s", name, e)

    def remove_user(self, name):
        if self.in_stack(name): raise dk.DeckError(f"{name} is in ARCHIDEKT_USERS, in the stack. Remove it there first")
        with self.editing:
            u, mine = self.user(name), self.is_me(name)
            self.db.set_setting("users", [x for x in self.users() if x["name"].lower() != name.lower()])
            for d in self.decks_of(u, mine):
                self.db.run("UPDATE decks SET archived=1 WHERE id=?", d["id"])
            self.unlink([*u["picks"], *u["seen"]])
            self.db.run("DELETE FROM owned WHERE user=?", u["name"])
            if mine:
                self.db.set_setting("username", None)

    def link(self, ids):
        """Decks added by link: Archidekt's list lacks the unlisted ones, so they stay until removed."""
        self.db.set_setting("linked", sorted({*self.db.get_setting("linked", []), *ids}))

    def unlink(self, ids):
        self.db.set_setting("linked", [i for i in self.db.get_setting("linked", []) if i not in set(ids)])

    def pick(self, deck_id, owner):
        """A deck of a known user was added by link."""
        if self.user(owner or ""):
            self.edit(owner, lambda u: u.update(picks=[*{*u["picks"], deck_id}]))
            self.link([deck_id])

    def drop(self, deck_id):
        """A deck was removed by hand: it must not come back with the next sync."""
        self.unlink([deck_id])
        for u in self.users():
            if deck_id in u["picks"]:
                self.edit(u["name"], lambda u: u.update(picks=[i for i in u["picks"] if i != deck_id],
                                                        seen=[*{*u["seen"], deck_id}]))

    def choose(self, name, picks):
        """The person's own choice of decks."""
        def change(u):
            held = {d["source_id"] for d in self.decks_of(u, self.is_me(name))}
            self.unlink({*u["picks"], *u["seen"], *held} - set(picks))
            u["seen"] = [*{*u["seen"], *u["picks"], *picks}]
            u["picks"] = picks
        self.edit(name, change)

    def decks_of(self, u, mine):
        if not mine:
            return self.db.all("SELECT * FROM decks WHERE source='archidekt' AND kind='other' AND archived=0"
                               " AND owner=? COLLATE NOCASE", u["name"])
        others = {x["name"].lower() for x in self.users() if x["name"].lower() != u["name"].lower()}
        linked = set(self.db.get_setting("linked", []))
        return [d for d in self.db.all("SELECT * FROM decks WHERE source='archidekt' AND kind='mine' AND archived=0")
                if (d["owner"] or "").lower() not in others or d["source_id"] in linked]

    # ----- when to sync

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        self.add_given()
        if self.users() and not self.state["finished"]:
            self.sync()
        else:
            self.sync_collection()      # a restart may have cut the last one short
        while True:
            now = dt.datetime.now()
            due = now.replace(hour=self.hour, minute=0, second=0, microsecond=0)
            if due <= now:
                due += dt.timedelta(days=1)
            time.sleep((due - now).total_seconds())
            self.add_given()
            self.sync()

    def trigger(self):
        threading.Thread(target=self.sync, daemon=True).start()

    # ----- decks

    def sync(self):
        self.again = True
        while self.again and self.users() and self.lock.acquire(blocking=False):
            self.again = False
            self.state.update(running=True, error=None)
            try:
                errors = []
                for u in self.users():
                    try:
                        found = self._pull(u["name"])
                        error = f"{len(found)} deck(s) could not be read. {found[0]}" if found else None
                    except dk.DeckError as e:
                        error = str(e)
                    self.edit(u["name"], lambda x: x.update(error=error))
                    errors += [error] if error else []
                self.state["error"] = errors[0] if errors else None
                self.state["finished"] = time.time()
                self.db.set_setting("last_sync", self.state["finished"])
            except Exception as e:
                log.exception("sync failed")
                self.state["error"] = f"Sync failed: {e}"
            finally:
                self.state["running"] = False
                self.lock.release()
            threading.Thread(target=self.sync_collection, daemon=True).start()

    def _pull(self, name):
        listed, mine = dk.archidekt_list(name), self.is_me(name)
        ids = [i["id"] for i in listed]

        def change(u):
            u["id"] = u["id"] or (listed[0].get("owner_id") if listed else None)
            if u["follow"]:
                u["picks"] = [*u["picks"], *(i for i in ids if i not in u["seen"] and i not in u["picks"])]
            u["seen"] = [*{*u["seen"], *ids}]
        self.edit(name, change)
        u = self.user(name)
        if not u:
            return []
        picks, kind, errors = set(u["picks"]), "mine" if mine else "other", []
        known = {d["source_id"]: d for d in self.decks_of(u, mine)}

        def fetch(deck_id):
            try:
                deck = dk.archidekt_deck(deck_id)
                if deck_id in set((self.user(name) or {"picks": []})["picks"]) | by_link:     # still wanted
                    self.db.save_deck(deck, kind)
            except dk.DeckError as e:
                errors.append(str(e))
            time.sleep(0.5)
        by_link = set(self.db.get_setting("linked", []))
        for item in listed:
            old = known.get(item["id"])
            if item["id"] not in picks:
                continue
            if old and old["source_updated"] == item["updated"]:
                # the flag can change without the card list changing
                self.db.run("UPDATE decks SET theorycrafted=? WHERE id=?", int(item["theorycrafted"]), old["id"])
            else:
                fetch(item["id"])
        for source_id, d in known.items():
            if source_id in ids and source_id in picks:
                continue
            if source_id in by_link and source_id not in ids:
                fetch(source_id)
            elif listed or source_id not in picks or (d["owner"] or "").lower() != name.lower():
                self.db.run("UPDATE decks SET archived=1 WHERE id=?", d["id"])
        return errors

    # ----- collections

    def sync_collection(self, force=()):
        """Reads the collections that are switched on: the ones in force now, the others at most twice a day. One that failed
        while this call waited its turn is left to the retries, which have their own pauses."""
        asked = time.monotonic()
        force, tried = {n.lower() for n in force}, set()
        with self.reading:
            while True:
                u = next((u for u in self.users() if u["collection"] and u["name"].lower() not in tried
                          and (u["name"].lower() in force or time.time() - (u["collected"] or 0) > STALE
                               and self.failed.get(u["name"].lower(), 0) <= asked)), None)
                if not u:
                    break
                tried.add(u["name"].lower())
                self._read(u)
            failed = any(u["collection"] and u["collection_error"] for u in self.users())
            if tried and failed and self.failures < len(RETRIES):
                again = threading.Timer(RETRIES[self.failures], self.sync_collection)
                again.daemon = True
                again.start()
                self.failures += 1
            elif not failed:
                self.failures = 0

    def _read(self, u):
        c, name = self.collection, u["name"]
        c.update(running=True, user=name, error=None, done=0, total=0)
        error = None
        try:
            user_id = u["id"] or dk.archidekt_user(name)["id"]
            owned, infos = dk.archidekt_collection(user_id, lambda d, t: c.update(done=d, total=t))
            with self.editing, self.db.together():
                now = self.user(name)
                if now and now["collection"]:       # not switched off meanwhile
                    self.db.save_cards(infos)
                    self.db.con.execute("DELETE FROM owned WHERE user=?", (name,))
                    self.db.con.executemany("INSERT INTO owned(name,user,qty) VALUES(?,?,?)"
                                            " ON CONFLICT(name,user) DO UPDATE SET qty=qty+excluded.qty",
                                            [(n, name, q) for n, q in owned.items()])
                self.edit(name, lambda x: x.update(id=user_id, collected=time.time()))
        except dk.DeckError as e:
            error = str(e)
        except Exception as e:
            log.exception("collection sync failed")
            error = f"Collection sync failed: {e}"
        finally:
            c.update(running=False, error=error)
            self.edit(name, lambda x: x.update(collection_error=error))
            if error:
                self.failed[name.lower()] = time.monotonic()

    def use_collection(self, name, on):
        self.edit(name, lambda u: u.update(collection=on, collected=None, collection_error=None))
        if on:
            threading.Thread(target=self.sync_collection, daemon=True).start()
        else:
            self.db.run("DELETE FROM owned WHERE user=?", name)
            if self.collection["user"] and self.collection["user"].lower() == name.lower():
                self.collection["error"] = None
