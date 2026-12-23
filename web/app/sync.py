"""Keeps the person's Archidekt decks mirrored: daily, and on demand."""
import datetime as dt
import logging
import threading
import time

from . import decks as dk

log = logging.getLogger("sync")


class Sync:
    def __init__(self, db, hour=4):
        self.db, self.hour = db, hour
        self.lock = threading.Lock()
        self.state = {"running": False, "error": None, "finished": db.get_setting("last_sync")}

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        if self.db.get_setting("username") and not self.state["finished"]:
            self.sync()
        while True:
            now = dt.datetime.now()
            due = now.replace(hour=self.hour, minute=0, second=0, microsecond=0)
            if due <= now:
                due += dt.timedelta(days=1)
            time.sleep((due - now).total_seconds())
            self.sync()

    def trigger(self):
        threading.Thread(target=self.sync, daemon=True).start()

    def sync(self):
        username = self.db.get_setting("username")
        if not username or not self.lock.acquire(blocking=False):
            return
        self.state.update(running=True, error=None)
        try:
            errors = self._pull(username)
            self.state["finished"] = time.time()
            self.db.set_setting("last_sync", self.state["finished"])
            if errors:
                self.state["error"] = f"{len(errors)} deck(s) could not be read. {errors[0]}"
        except dk.DeckError as e:
            self.state["error"] = str(e)
        except Exception as e:
            log.exception("sync failed")
            self.state["error"] = f"Sync failed: {e}"
        finally:
            self.state["running"] = False
            self.lock.release()

    def _pull(self, username):
        listed = dk.archidekt_list(username)
        known = {d["source_id"]: d for d in
                 self.db.all("SELECT * FROM decks WHERE source='archidekt' AND kind='mine'")}
        errors = []
        for item in listed:
            old = known.get(item["id"])
            if old and not old["archived"] and old["source_updated"] == item["updated"]:
                # the flag can change without the card list changing
                self.db.run("UPDATE decks SET theorycrafted=? WHERE id=?", int(item["theorycrafted"]), old["id"])
                continue
            try:
                self.db.save_deck(dk.archidekt_deck(item["id"]), "mine")
            except dk.DeckError as e:
                errors.append(str(e))
            time.sleep(0.5)
        # Unlisted and private decks are never in the list; ones added by link stay until removed.
        ids = {i["id"] for i in listed}
        by_link = set(self.db.get_setting("linked", []))
        for source_id, d in known.items():
            if source_id in ids:
                continue
            if source_id in by_link:
                try:
                    self.db.save_deck(dk.archidekt_deck(source_id), "mine")
                except dk.DeckError as e:
                    errors.append(str(e))
            elif listed or (d["owner"] or "").lower() != username.lower():
                self.db.run("UPDATE decks SET archived=1 WHERE id=?", d["id"])
        return errors
