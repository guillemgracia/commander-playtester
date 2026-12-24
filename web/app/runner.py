"""Prepares runs (opponents, legality) and feeds games to the Forge engine."""
import json
import logging
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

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

    def check(self, dck, timeout=60):
        """(cards Forge lacks, cards its AI plays badly). The second is None from an engine that can't say."""
        r = self.http.post("/check", json={"dck": dck}, timeout=timeout)
        r.raise_for_status()
        return r.json()["unsupported"], r.json().get("weak")

    def start(self, game_id, seed, seats, timeout_s):
        """Queues a game. Returns why the engine refused it, or None."""
        r = self.http.post("/games", json={"id": game_id, "seed": seed, "timeout_s": timeout_s, "seats": seats})
        if r.status_code == 400:
            return f"The engine refused the game: {r.text[:300]}"
        r.raise_for_status()

    def rebuild(self, game_id, body):
        """Queues a video game for Forge to play from its list of plays. Returns why the engine refused it, or None."""
        r = self.http.post("/rebuild", json={"id": game_id, **body})
        if r.status_code == 400:
            return f"The engine refused the game: {r.text[:300]}"
        r.raise_for_status()

    def rebuilt_record(self, game_id):
        r = self.http.get(f"/games/{game_id}/record")
        return r.content if r.status_code == 200 else None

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

    def records(self):
        """The training records the engine keeps: [{key, time}]. Nothing from an engine that cannot list them."""
        r = self.http.get("/records")
        if r.status_code == 404:
            return []
        r.raise_for_status()
        return r.json()["records"]

    def record(self, key):
        r = self.http.get(f"/records/{key}")
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.content

    def cancel(self, game_id):
        try:
            self.http.delete(f"/games/{game_id}")
        except httpx.HTTPError:
            pass


def engine_id(game):
    """Row ids are reused after a delete, so the seed is part of the id the engine sees."""
    return f"{game['id']}-{game['seed']}"


def deal(rng, pool, games):
    """Three opponents a game. Nobody plays twice before everyone has played once."""
    out, bag = [], []
    for _ in range(games):
        if len(bag) < 3:
            left = [p["deck_id"] for p in bag]
            rest = [p for p in pool if p["deck_id"] not in left]
            rng.shuffle(rest)
            bag += rest
        out.append(bag[:3])
        bag = bag[3:]
    return out


def share(cards, bad):
    """Percent of the cards that are not in bad. 100 only when none is."""
    total = sum(c["qty"] for c in cards)
    return int(100 * (total - sum(c["qty"] for c in cards if c["name"] in bad)) / total) if total else 0


POOL = 60           # most different opponents in one run
LOOKUPS = 5         # EDHREC pages asked for at a time
REFRESH = 30 * 86400        # how long an EDHREC average is kept


class Runner:
    def __init__(self, db, engine, timeout_s=900, matches=None):
        self.db, self.engine, self.timeout_s, self.matches = db, engine, timeout_s, matches
        self.wake = threading.Event()
        self.checked = {}      # snapshot -> (until, renames, unsupported, weak)
        self.silent = 0        # the engine did not answer a question for a page; leave it alone until then
        self.popular = self.changers = None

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
            self.fail(run, str(e))
        except httpx.HTTPError:
            raise               # the engine is away: this run waits for it
        except Exception as e:
            log.exception("run %s can't be prepared", run["id"])
            self.fail(run, f"Something went wrong: {e!r}")      # or it would hold up every later run

    def fail(self, run, why):
        self.db.run("UPDATE runs SET status='failed', note=? WHERE id=? AND status='preparing'", why, run["id"])

    def examine(self, name, snapshot, timeout=60):
        """What the engine makes of a card list: (until, names Forge uses instead, cards it lacks, cards its AI plays
        badly or None). Asked again every few minutes, because an engine update can change the answer."""
        if time.time() > self.checked.get(snapshot, (0,))[0]:
            cards = self.db.cards(snapshot)
            missing, weak = self.engine.check(dk.to_dck(name, cards), timeout)
            full = {dk.forge_name(c): c["name"] for c in cards if dk.forge_name(c) != c["name"]}
            retry = {m: full[m] for m in missing if m in full}
            if retry:
                still, weak = self.engine.check(dk.to_dck(name, cards, retry), timeout)
                retry = {k: v for k, v in retry.items() if v not in still}
                missing = [m for m in missing if m not in retry]
            if weak is not None:
                weak = sorted({c["name"] for c in cards if dk.forge_name(c) in weak or c["name"] in weak})
            self.checked[snapshot] = (time.time() + 300, retry, missing, weak)
        return self.checked[snapshot]

    def playable(self, name, snapshot, substitute):
        """Returns (dck, unsupported cards). Two-faced cards get the name Forge knows."""
        cards = self.db.cards(snapshot)
        _, renames, missing, _ = self.examine(name, snapshot)
        if missing and substitute:
            commander_names = {dk.forge_name(c) for c in cards if c["commander"]}
            if commander_names & set(missing):
                raise dk.DeckError(f"Forge does not know the commander of {name}")
            identity = "".join(c["colors"] for c in cards if c["commander"])
            own = [c for c in cards if c["name"] in dk.BASICS.values()]
            basic = max(own, key=lambda c: c["qty"])["name"] if own else dk.BASICS.get(identity[:1], "Wastes")
            renames = {**renames, **{m: basic for m in missing}}
        return dk.to_dck(name, cards, renames), missing

    def ability(self, name, snapshot):
        """How well the AI can play a deck: {knows: percent, weak: names, lacks: names, commander: the
        commanders among those, which matter far more than one card in 100}. None when unknown."""
        if time.time() < self.silent and time.time() > self.checked.get(snapshot, (0,))[0]:
            return None
        try:
            _, _, lacks, weak = self.examine(name, snapshot, 5)
        except (httpx.HTTPError, ValueError, KeyError):
            self.silent = time.time() + 30
            return None
        if weak is None:
            return None
        cards = self.db.cards(snapshot)
        lacks = {c["name"] for c in cards if dk.forge_name(c) in lacks}
        return {"knows": share(cards, {*weak, *lacks}), "weak": weak, "lacks": sorted(lacks),
                "commander": [c["name"] for c in cards if c["commander"] and c["name"] in {*weak, *lacks}]}

    def prepare(self, run):
        hero = self.db.one("SELECT * FROM decks WHERE id=?", run["deck_id"])
        rng = random.Random(run["seed"])
        dck, missing = self.playable(hero["name"], run["snapshot"], run["substitute"])
        if missing and not run["substitute"]:
            raise dk.DeckError("Forge does not have these cards: " + ", ".join(missing))
        note = "Replaced with basic lands: " + ", ".join(missing) if missing else None
        skill = self.ability(hero["name"], run["snapshot"]) or {}
        hero_seat = {"ai_knows": skill.get("knows"), "ai_weak": skill.get("weak", []), "deck_id": hero["id"], "name": hero["name"], "snapshot": run["snapshot"],
                     "bracket": hero["my_bracket"] or hero["bracket"] or dk.estimate_bracket(self.db.cards(run["snapshot"])),
                     "ai": run["ai"], "dck": dck}

        spec = json.loads(run["opponents"])
        pool = self.random_pool(rng, spec.get("bracket"), hero, run) if spec["mode"] == "random" else None
        if pool and any(s["ai_knows"] is None for s in pool):
            old = "The engine could not say which decks the AI can play fully, so the opponents were not checked for that. Update the engine"
            note = f"{note}. {old}" if note else old
        if pool and len(pool) < min(POOL, 3 * run["games"]):
            few = f"Only {len(pool)} {'' if spec.get('bracket') is None else 'bracket %d ' % spec['bracket']}EDHREC decks fit that the AI can play fully, so some play more than once"
            note = f"{note}. {few}" if note else few
        chosen = [self.opponent_seat(i, run) for i in spec["deck_ids"]] if pool is None else None

        dealt = deal(rng, pool, run["games"]) if pool else None
        with self.db.together():
            if not self.db.one("SELECT 1 FROM runs WHERE id=? AND status='preparing'", run["id"]):
                return              # stopped or deleted while it was being prepared
            self.db.run("DELETE FROM games WHERE run_id=?", run["id"])      # left by an earlier try that was cut off
            for idx in range(run["games"]):
                others = list(chosen) if chosen else dealt[idx]
                position = idx % 4       # every seat equally often, so turn order evens out
                seats = others[:position] + [hero_seat] + others[position:]
                self.db.run("INSERT INTO games(run_id,idx,seed,hero,seats,status) VALUES(?,?,?,?,?,'waiting')",
                            run["id"], idx, rng.randrange(1, 2**31), position, json.dumps(seats))
            self.db.run("UPDATE runs SET status='running', note=? WHERE id=?", note, run["id"])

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
        skill = self.ability(deck["name"], deck["snapshot"]) or {}
        return {"ai_knows": skill.get("knows"), "ai_weak": skill.get("weak", []),
                "deck_id": deck["id"], "name": deck["name"], "snapshot": deck["snapshot"],
                "bracket": deck["my_bracket"] or deck["bracket"] or dk.estimate_bracket(self.db.cards(deck["snapshot"])),
                "ai": run["opponent_ai"], "dck": dck}

    def random_pool(self, rng, bracket, hero, run):
        """EDHREC average decks at one bracket that the AI can play in full: enough for three new ones a game, the least
        played by this deck first, and never with its own commander."""
        if not self.popular or time.time() - self.popular[0] > 86400:
            self.popular = (time.time(), dk.edhrec_popular())
        if bracket and bracket <= 3 and (not self.changers or time.time() - self.changers[0] > 86400):
            self.changers = (time.time(), dk.game_changers())
        own = {dk.edhrec_slug(c["name"]) for c in self.db.cards(run["snapshot"]) if c["commander"]}
        level = bracket or "any"
        met = {r["id"]: r["n"] for r in self.db.all(
            "SELECT d.id, COUNT(*) n FROM games g JOIN runs r ON r.id=g.run_id, json_each(g.seats) s"
            " JOIN decks d ON d.id=json_extract(s.value,'$.deck_id') WHERE r.deck_id=? AND d.source='edhrec' GROUP BY d.id", hero["id"])}
        known = self.db.get_setting("edhrec_known", {})     # what each lookup gave: [time, deck id, or 0 when it is no use]
        slugs = [s for s in self.popular[1] if s not in own]
        rng.shuffle(slugs)
        slugs.sort(key=lambda s: met.get(known.get(f"{s}/{level}", [0, 0])[1], 0))
        size = min(POOL, 3 * run["games"])
        pool, last_error, unreachable, until = {}, None, 0, time.time() + 240

        def fetch(slug):
            try:
                return slug, self.fetch_average(slug, bracket)
            except dk.DeckError as e:
                return slug, e
        with ThreadPoolExecutor(LOOKUPS) as threads:
            for i in range(0, len(slugs), LOOKUPS):
                if len(pool) >= size or unreachable >= 3 or (len(pool) >= 3 and time.time() > until):
                    break
                if not self.db.one("SELECT 1 FROM runs WHERE id=? AND status='preparing'", run["id"]):
                    break
                group = slugs[i:i + LOOKUPS]
                old = [s for s in group if time.time() - known.get(f"{s}/{level}", [0])[0] > REFRESH]
                if old:
                    self.db.run("UPDATE runs SET note=? WHERE id=? AND status='preparing'",
                                f"Finding opponents the AI can play, {len(pool)} of {size}", run["id"])
                    for slug, found in threads.map(fetch, old):
                        if isinstance(found, dk.DeckError):
                            last_error = found
                            unreachable += 1
                        else:
                            known[f"{slug}/{level}"] = [time.time(), found]
                            unreachable = 0
                    self.db.set_setting("edhrec_known", known)
                for slug in group:
                    deck_id = known.get(f"{slug}/{level}", [0, 0])[1]
                    if not deck_id or len(pool) >= size:
                        continue
                    try:
                        seat = self.opponent_seat(deck_id, {**run, "substitute": 0})
                    except dk.DeckError as e:
                        last_error = e
                        continue
                    if seat["ai_knows"] in (100, None):     # None: an engine too old to say, which the run notes
                        pool[deck_id] = seat
        if len(pool) < 3:
            if unreachable:
                raise dk.DeckError(f"Could not find three EDHREC opponents. Last problem: {last_error}")
            raise dk.DeckError(f"Found {len(pool)} EDHREC decks{' of bracket %d' % bracket if bracket else ''} that the AI can play fully, and a game needs three."
                               " Pick another bracket, or choose the opponents yourself.")
        return list(pool.values())

    def fetch_average(self, slug, bracket):
        """The id of the stored deck, or 0 when EDHREC has none that suits the bracket."""
        try:
            deck = dk.edhrec_deck(slug, bracket)
        except dk.Missing:
            return 0
        if not dk.fits_bracket(deck, bracket, self.changers[1] if self.changers else set()):
            return 0
        old = self.db.one("SELECT kind FROM decks WHERE source='edhrec' AND source_id=? AND archived=0", deck["source_id"])
        return self.db.save_deck(deck, old["kind"] if old else "pool")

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
