"""Prepares runs (opponents, legality) and feeds games to the Forge engine."""
import json
import logging
import random
import threading
import time

import httpx

from . import decks as dk

log = logging.getLogger("runner")


class Engine:
    def __init__(self, url):
        self.http = httpx.Client(base_url=url, timeout=60, trust_env=False)

    def health(self):
        try:
            r = self.http.get("/health", timeout=5)
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError):
            return None

    def check(self, dck):
        r = self.http.post("/check", json={"dck": dck})
        r.raise_for_status()
        return r.json()["unsupported"]

    def start(self, game_id, seed, seats, timeout_s):
        """Queues a game. Returns why the engine refused it, or None."""
        r = self.http.post("/games", json={"id": game_id, "seed": seed, "timeout_s": timeout_s, "seats": seats})
        if r.status_code == 400:
            return f"The engine refused the game: {r.text[:300]}"
        r.raise_for_status()

    def get(self, game_id):
        r = self.http.get(f"/games/{game_id}")
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()

    def log(self, game_id):
        r = self.http.get(f"/games/{game_id}/log")
        return r.text if r.status_code == 200 else None

    def replay(self, game_id):
        """The gzipped replay as the engine wrote it, or None from an engine that has none."""
        r = self.http.get(f"/games/{game_id}/replay")
        return r.content if r.status_code == 200 else None

    def cancel(self, game_id):
        try:
            self.http.delete(f"/games/{game_id}")
        except httpx.HTTPError:
            pass


def engine_id(game):
    """Row ids are reused after a delete, so the seed is part of the id the engine sees."""
    return f"{game['id']}-{game['seed']}"


class Runner:
    def __init__(self, db, engine, timeout_s=900, matches=None):
        self.db, self.engine, self.timeout_s, self.matches = db, engine, timeout_s, matches
        self.wake = threading.Event()
        self.checked = {}      # snapshot -> (renames, unsupported)
        self.popular = None

    def start(self):
        threading.Thread(target=self._loop, args=(self._prepare_next, 2), daemon=True).start()
        threading.Thread(target=self._loop, args=(self._tick, 2), daemon=True).start()

    def _loop(self, step, pause):
        while True:
            try:
                step()
            except httpx.HTTPError as e:
                log.warning("engine unavailable: %s", e)
                time.sleep(5)
            except Exception:
                log.exception("runner step failed")
                time.sleep(5)
            self.wake.wait(pause)
            self.wake.clear()

    # ----- preparing a run

    def _prepare_next(self):
        run = self.db.one("SELECT * FROM runs WHERE status='preparing' ORDER BY id LIMIT 1")
        if not run or not self.engine.health():
            return
        try:
            self.prepare(run)
        except dk.DeckError as e:
            self.db.run("UPDATE runs SET status='failed', note=? WHERE id=? AND status='preparing'", str(e), run["id"])

    def playable(self, name, snapshot, substitute):
        """Returns (dck, unsupported cards). Two-faced cards get the name Forge knows."""
        cards = self.db.cards(snapshot)
        if snapshot not in self.checked:
            missing = self.engine.check(dk.to_dck(name, cards))
            full = {dk.forge_name(c): c["name"] for c in cards if dk.forge_name(c) != c["name"]}
            retry = {m: full[m] for m in missing if m in full}
            if retry:
                still = self.engine.check(dk.to_dck(name, cards, retry))
                retry = {k: v for k, v in retry.items() if v not in still}
                missing = [m for m in missing if m not in retry]
            self.checked[snapshot] = (retry, missing)
        renames, missing = self.checked[snapshot]
        if missing and substitute:
            commander_names = {dk.forge_name(c) for c in cards if c["commander"]}
            if commander_names & set(missing):
                raise dk.DeckError(f"Forge does not know the commander of {name}")
            identity = "".join(c["colors"] for c in cards if c["commander"])
            own = [c for c in cards if c["name"] in dk.BASICS.values()]
            basic = max(own, key=lambda c: c["qty"])["name"] if own else dk.BASICS.get(identity[:1], "Wastes")
            renames = {**renames, **{m: basic for m in missing}}
        return dk.to_dck(name, cards, renames), missing

    def prepare(self, run):
        hero = self.db.one("SELECT * FROM decks WHERE id=?", run["deck_id"])
        rng = random.Random(run["seed"])
        dck, missing = self.playable(hero["name"], run["snapshot"], run["substitute"])
        if missing and not run["substitute"]:
            raise dk.DeckError("Forge does not have these cards: " + ", ".join(missing))
        note = "Replaced with basic lands: " + ", ".join(missing) if missing else None
        hero_seat = {"deck_id": hero["id"], "name": hero["name"], "snapshot": run["snapshot"],
                     "ai": run["ai"], "dck": dck}

        spec = json.loads(run["opponents"])
        pool = self.random_pool(rng, spec.get("bracket"), hero, run) if spec["mode"] == "random" else None
        chosen = [self.opponent_seat(i, run) for i in spec["deck_ids"]] if pool is None else None

        for idx in range(run["games"]):
            others = list(chosen) if chosen else rng.sample(pool, 3)
            position = idx % 4       # every seat equally often, so turn order evens out
            seats = others[:position] + [hero_seat] + others[position:]
            self.db.run("INSERT INTO games(run_id,idx,seed,hero,seats,status) VALUES(?,?,?,?,?,'waiting')",
                        run["id"], idx, rng.randrange(1, 2**31), position, json.dumps(seats))
        self.db.run("UPDATE runs SET status='running', note=? WHERE id=? AND status='preparing'", note, run["id"])
        # stopped while it was being prepared
        self.db.run("UPDATE games SET status='stopped' WHERE run_id=? AND status='waiting' AND "
                    "(SELECT status FROM runs WHERE id=run_id)!='running'", run["id"])

    def opponent_seat(self, deck_id, run, strict=True):
        deck = self.db.one("SELECT * FROM decks WHERE id=?", deck_id)
        if not deck:
            raise dk.DeckError("One of the opponents was removed")
        bad = dk.problems(self.db.cards(deck["snapshot"]))
        if bad:
            raise dk.DeckError(f"{deck['name']}: {bad[0]}")
        dck, missing = self.playable(deck["name"], deck["snapshot"], run["substitute"])
        if missing and not run["substitute"]:
            raise dk.DeckError(f"Forge does not have these cards of {deck['name']}: " + ", ".join(missing))
        return {"deck_id": deck["id"], "name": deck["name"], "snapshot": deck["snapshot"],
                "ai": run["opponent_ai"], "dck": dck}

    def random_pool(self, rng, bracket, hero, run):
        """Up to 12 EDHREC average decks at one bracket, never with the tested deck's commander."""
        if not self.popular or time.time() - self.popular[0] > 86400:
            self.popular = (time.time(), dk.edhrec_popular())
        own = {dk.edhrec_slug(c["name"]) for c in self.db.cards(run["snapshot"]) if c["commander"]}
        slugs = [s for s in self.popular[1] if s not in own]
        rng.shuffle(slugs)
        size = 3 if run["games"] == 1 else min(12, max(6, run["games"] // 4))
        pool, last_error = [], None
        for slug in slugs[:size * 3]:
            if len(pool) == size:
                break
            source_id = f"{slug}/{bracket or 'any'}"
            row = self.db.one("SELECT id FROM decks WHERE source='edhrec' AND source_id=?", source_id)
            try:
                if row:
                    deck_id = row["id"]
                else:
                    deck_id = self.db.save_deck(dk.edhrec_deck(slug, bracket), "edhrec")
                    time.sleep(0.5)
                pool.append(self.opponent_seat(deck_id, run))
            except dk.DeckError as e:
                last_error = e
        if len(pool) < 3:
            raise dk.DeckError(f"Could not find three playable EDHREC opponents. Last problem: {last_error}")
        return pool

    # ----- playing

    def _tick(self):
        for g in self.db.all("SELECT * FROM games WHERE status='sent'"):
            self.collect(g)
        self.db.run("UPDATE runs SET status='done' WHERE status='running' AND NOT EXISTS("
                    "SELECT 1 FROM games WHERE run_id=runs.id AND status IN('waiting','sent'))")
        waiting = self.db.one("SELECT COUNT(*) n FROM games WHERE status='waiting'")["n"]
        if not waiting:
            return
        health = self.engine.health()
        if not health:
            return
        busy = self.db.one("SELECT COUNT(*) n FROM games WHERE status='sent'")["n"]
        free = max(1, health.get("workers") or 1) - busy
        if free <= 0:
            return
        for g in self.db.all("SELECT * FROM games WHERE status='waiting' ORDER BY run_id, idx LIMIT ?", free):
            seats = [{k: s[k] for k in ("name", "dck", "ai")} for s in json.loads(g["seats"])]
            refused = self.engine.start(engine_id(g), g["seed"], seats, self.timeout_s)
            self.db.run("UPDATE games SET status=?, error=? WHERE id=? AND status='waiting'",
                        "failed" if refused else "sent", refused, g["id"])
            if not self.db.one("SELECT 1 FROM games WHERE id=? AND status='sent'", g["id"]):
                self.engine.cancel(engine_id(g))      # stopped in the meantime

    def collect(self, g):
        state = self.engine.get(engine_id(g))
        if state is None:            # the engine restarted and lost it: play it again
            self.db.run("UPDATE games SET status='waiting' WHERE id=? AND status='sent'", g["id"])
        elif state["status"] in ("done", "failed"):
            ok = state["status"] == "done" and state.get("result")
            if ok and self.matches and (raw := self.engine.replay(engine_id(g))):
                self.matches.keep(g, raw)
            self.db.run("UPDATE games SET status=?, result=?, error=?, log=? WHERE id=? AND status='sent'",
                        "done" if ok else "failed", json.dumps(state.get("result")) if ok else None,
                        None if ok else (state.get("error") or "The engine gave no result"),
                        self.engine.log(engine_id(g)), g["id"])
            self.engine.cancel(engine_id(g))     # stored here now, so the engine can forget it

    def stop(self, run_id):
        sent = self.db.all("SELECT id, seed FROM games WHERE run_id=? AND status='sent'", run_id)
        self.db.run("UPDATE runs SET status='stopped' WHERE id=? AND status IN('preparing','running')", run_id)
        self.db.run("UPDATE games SET status='stopped' WHERE run_id=? AND status IN('waiting','sent')", run_id)
        for g in sent:
            self.engine.cancel(engine_id(g))
