import base64
import json
import logging
import os
import random
import secrets
import threading
import time
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import decks as dk, stack
from .agent import MODELS, Agent
from .db import DB
from .judge import Judge, routes as judge_routes
from .llm import LLM, routes as llm_routes
from .matches import Matches
from .library import Library, routes as library_routes
from .prompts import routes as prompt_routes
from .rebuild import Rebuilder
from .reviews import Reviews, routes as review_routes
from .runner import Engine, Runner
from .stats import by_players, stand_ins, summarize
from .sync import Sync
from .videos import Videos, routes as video_routes

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)

db = DB(os.environ.get("DB_PATH", "/data/playtester.db"))
if os.environ.get("ARCHIDEKT_USER") and not db.get_setting("username"):
    db.set_setting("username", os.environ["ARCHIDEKT_USER"].strip())
engine = Engine(os.environ.get("ENGINE_URL", "http://engine:8081"))
DATA = Path(os.environ.get("DB_PATH", "/data/playtester.db")).parent
matches = Matches(db, DATA, os.environ.get("GAME_LIBRARY") or Path(__file__).parents[2] / "dataset/games/mage-bench",
                  lambda names: db.save_cards(dk.lookup_cards(names)))
runner = Runner(db, engine, stack.number("GAME_TIMEOUT_S", 900, 10, 7200), matches)
sync = Sync(db, stack.number("SYNC_HOUR", 4, 0, 23), os.environ.get("ARCHIDEKT_USERS", ""))
library = Library(db, matches, engine, DATA / "matches.db")
matches.levels = library.levels
agent = Agent(db, os.environ.get("CLAUDE_HOME") or DATA / "claude")
llm = LLM(db, agent)
rebuilder = Rebuilder(matches, engine)
videos = Videos(db, DATA, llm, rebuilder=rebuilder)
matches.noted = lambda match_id: library.one("SELECT 1 FROM notes WHERE match_id=? AND step IS NOT NULL", match_id) is not None
match_judge = Judge(db, matches)
PASSWORD = os.environ.get("APP_PASSWORD", "")
STATIC = Path(__file__).parent.parent / "static"


@asynccontextmanager
async def lifespan(_):
    runner.start()
    sync.start()
    videos.start()
    library.start()
    match_judge.start()
    rebuilder.start()
    yield
    videos.close()


app = FastAPI(title="Commander playtester", lifespan=lifespan)
app.include_router(video_routes(videos))
app.include_router(llm_routes(llm))
app.include_router(prompt_routes(videos.prompts, videos.look_for_prompts, lambda: bool(videos.secret("github_token"))))
app.include_router(judge_routes(match_judge))
app.add_middleware(GZipMiddleware, minimum_size=20_000)
app.include_router(library_routes(library))
app.include_router(review_routes(Reviews(library)))


@app.middleware("http")
async def password(request: Request, call_next):
    if PASSWORD and request.url.path != "/healthz":
        given = ""
        kind, _, value = request.headers.get("authorization", "").partition(" ")
        if kind.lower() == "bearer":
            given = value
        elif kind.lower() == "basic":
            try:
                given = base64.b64decode(value).decode().partition(":")[2]
            except ValueError:
                pass
        if not secrets.compare_digest(given.encode(), PASSWORD.encode()):
            return Response("Password needed", 401, {"WWW-Authenticate": 'Basic realm="Commander playtester"'})
    return await call_next(request)


@app.exception_handler(dk.DeckError)
async def deck_error(_, exc):
    return Response(json.dumps({"detail": str(exc)}), 400, media_type="application/json")


@app.exception_handler(OverflowError)
async def no_such_number(*_):
    return Response('{"detail": "Not found"}', 404, media_type="application/json")     # an id too large for the database


def need(row):
    if not row:
        raise HTTPException(404, "Not found")
    return row


def games_of(deck_id, snapshot=None):
    sql = ("SELECT g.status, g.hero, g.result, r.snapshot, r.ai, r.opponent_ai FROM games g JOIN runs r ON r.id=g.run_id"
           " WHERE r.deck_id=? AND g.status IN('done','failed')")
    return db.all(sql + " AND r.snapshot=?", deck_id, snapshot) if snapshot else db.all(sql, deck_id)


@lru_cache(maxsize=1000)
def _score(deck_id, snapshot, _):
    s = summarize(games_of(deck_id, snapshot))
    return s["games"], s["win_rate"]


def score(deck_id, snapshot):
    """(games, win rate). The page asks every few seconds, so finished games are only read again when they changed."""
    mark = db.one("SELECT COUNT(*) n, TOTAL(g.seed) seeds, TOTAL(g.status='done') done FROM games g JOIN runs r ON r.id=g.run_id"
                  " WHERE r.deck_id=? AND r.snapshot=? AND g.status IN('done','failed')", deck_id, snapshot)
    return _score(deck_id, snapshot, tuple(mark.values()))


def public_deck(d):
    cards = db.cards(d["snapshot"])
    commanders = [c for c in cards if c["commander"]]
    identity = {x for c in commanders for x in c["colors"]}
    games, win_rate = score(d["id"], d["snapshot"])
    skill = runner.ability(d["name"], d["snapshot"])
    return {"ai": skill,       # how much of the deck the playtest AI can play
            **{k: d[k] for k in ("id", "source", "source_id", "kind", "name", "owner", "art", "bracket", "my_bracket")},
            "commanders": [c["name"] for c in commanders],
            "colors": [x for x in "WUBRG" if x in identity],
            "theorycrafted": bool(d["theorycrafted"]),
            "estimate": dk.estimate_bracket(cards),
            "game_changers": [c["name"] for c in cards if c.get("game_changer")],
            "problems": dk.problems(cards),
            "games": games, "win_rate": win_rate}


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/api/status")
def status():
    return {"username": db.get_setting("username"), "sync": sync.state,
            "collection": {**sync.collection, "cards": db.one("SELECT COALESCE(SUM(qty),0) n FROM collection")["n"]},
            "users": [u["name"] for u in sync.users()], "engine": engine.health()}


class NewUser(BaseModel):
    username: str = Field(min_length=1, max_length=200)


class UserChange(BaseModel):
    collection: bool | None = None
    follow: bool | None = None
    picks: list[str] | None = Field(None, max_length=5000)


@app.get("/api/archidekt/users")
def list_users():
    cards = {r["user"].lower(): r["n"] for r in db.all("SELECT user, SUM(qty) n FROM owned GROUP BY user")}
    reading = sync.collection["user"] if sync.collection["running"] else None
    return [{"name": u["name"], "me": sync.is_me(u["name"]), "follow": u["follow"], "decks": len(sync.decks_of(u, sync.is_me(u["name"]))),
             "error": u["error"], "collection": u["collection"], "cards": cards.get(u["name"].lower(), 0), "collected": u["collected"],
             "collection_error": u["collection_error"], "reading": u["name"] == reading and
             {k: sync.collection[k] for k in ("done", "total")}} for u in sync.users()]


@app.post("/api/archidekt/users", status_code=201)
def add_user(body: NewUser):
    u = sync.add_user(body.username)
    sync.trigger()
    return {"name": u["name"], "me": sync.is_me(u["name"])}


@app.get("/api/archidekt/users/{name}/decks")
def user_decks(name: str):
    """What can be picked: the public decks, and the ones added by link."""
    u = need(sync.user(name))
    listed = dk.archidekt_list(u["name"])
    ids, held = {i["id"] for i in listed}, sync.decks_of(u, sync.is_me(name))
    extra = [{"id": d["source_id"], "name": d["name"], "theorycrafted": bool(d["theorycrafted"]), "unlisted": True}
             for d in held if d["source_id"] not in ids and d["source_id"] in u["picks"] + db.get_setting("linked", [])]
    return {"follow": u["follow"], "decks": [
        {**{k: i[k] for k in ("id", "name", "theorycrafted")}, "unlisted": False,
         "picked": i["id"] in u["picks"] or (u["follow"] and i["id"] not in u["seen"])} for i in listed]
        + [{**e, "picked": True} for e in extra]}


@app.put("/api/archidekt/users/{name}")
def change_user(name: str, body: UserChange):
    u = need(sync.user(name))
    if body.follow is not None:
        sync.edit(name, lambda x: x.update(follow=body.follow))
    if body.picks is not None:
        sync.choose(name, body.picks)
    if body.collection is not None and body.collection != u["collection"]:
        sync.use_collection(name, body.collection)
    if body.follow is not None or body.picks is not None:
        sync.trigger()
    return {"ok": True}


@app.delete("/api/archidekt/users/{name}")
def remove_user(name: str):
    need(sync.user(name))
    sync.remove_user(name)
    return {"ok": True}


@app.post("/api/archidekt/users/{name}/collection", status_code=202)
def read_collection(name: str):
    if not need(sync.user(name))["collection"]:
        raise HTTPException(400, "That collection is switched off")
    threading.Thread(target=sync.sync_collection, args=([name],), daemon=True).start()
    return {"ok": True}


@app.post("/api/sync", status_code=202)
def sync_now():
    if not sync.users():
        raise HTTPException(400, "Add your Archidekt user first")
    sync.trigger()
    return {"ok": True}


@app.get("/api/decks")
def list_decks():
    return [public_deck(d) for d in db.all("SELECT * FROM decks WHERE archived=0 AND kind!='pool' ORDER BY name COLLATE NOCASE")]


class Import(BaseModel):
    link: str = ""
    text: str = Field("", max_length=50_000)
    name: str = Field("", max_length=120)
    commander: str = Field("", max_length=200)
    edhrec: str = Field("", max_length=200)
    bracket: int | None = Field(None, ge=1, le=5)
    mine: bool = False


@app.post("/api/decks")
def import_deck(body: Import):
    kind = "mine" if body.mine else "other"
    if body.link.strip():
        deck_id = dk.archidekt_id(body.link)
        if not deck_id:
            raise dk.DeckError("That is not an Archidekt deck link")
        deck = dk.archidekt_deck(deck_id)
        if (deck["owner"] or "").lower() == (db.get_setting("username") or "").lower():
            kind = "mine"
        if kind == "mine":
            sync.link([deck["source_id"]])
        if kind == "other" or sync.is_me(deck["owner"] or ""):
            sync.pick(deck["source_id"], deck["owner"])
    elif body.edhrec.strip():
        deck = dk.edhrec_deck(dk.edhrec_slug(body.edhrec), body.bracket)
        kind = "edhrec"
    else:
        if not body.name.strip():
            raise dk.DeckError("Give the deck a name")
        deck = dk.parse_text(body.text, body.name.strip(), body.commander)
        deck["bracket"] = body.bracket
    return {"id": db.save_deck(deck, kind)}


learning, lookups = set(), threading.Lock()


def look_up(names):
    with lookups:       # one at a time, and saved in parts so pictures show up while the rest is on its way
        for i in range(0, len(names), 45):
            try:
                db.save_cards(dk.lookup_cards(names[i:i + 45]))
            except dk.DeckError as e:
                logging.warning("card lookup: %s", e)
                learning.difference_update(names[i:])
                return


def learn_cards(names):
    """Looks cards up in the background, each name once: pasted and EDHREC lists carry only names."""
    names = [n for n in names if n not in learning]
    if names:
        learning.update(names)
        threading.Thread(target=look_up, args=(names,), daemon=True).start()


def suggestions(deck_id, cards):
    here = {c["name"] for c in cards}
    out = []
    for s in db.all("SELECT * FROM suggestions WHERE deck_id=? ORDER BY id DESC", deck_id):
        info = db.card(s["add_card"]) if s["add_card"] else None
        old = db.card(s["cut_card"]) if s["cut_card"] else None
        out.append({**{k: s[k] for k in ("id", "add_card", "cut_card", "reason", "status")},
                    "add": info, "cut": old, "owned": db.owned(s["add_card"]) if s["add_card"] else None,
                    "applied": (not s["add_card"] or s["add_card"] in here) and (not s["cut_card"] or s["cut_card"] not in here)})
    return out


@app.get("/api/decks/{deck_id}")
def get_deck(deck_id: int):
    d = need(db.one("SELECT * FROM decks WHERE id=?", deck_id))
    versions = []
    for v in db.all("SELECT * FROM deck_versions WHERE deck_id=? ORDER BY created DESC", deck_id):
        s = summarize(games_of(deck_id, v["hash"]))
        if s["games"] or v["hash"] == d["snapshot"]:
            versions.append({"hash": v["hash"], "created": v["created"], "current": v["hash"] == d["snapshot"],
                             **{k: s[k] for k in ("games", "wins", "win_rate", "interval")}})
    played = games_of(deck_id, d["snapshot"])
    cards = db.cards(d["snapshot"])
    skill = runner.ability(d["name"], d["snapshot"]) or {"weak": [], "lacks": []}
    for c in cards:
        c["weak"], c["lacks"] = c["name"] in skill["weak"], c["name"] in skill["lacks"]
        c.update({k: v for k, v in (db.card(c["name"]) or {}).items() if k in dk.IN_DECK and c.get(k) in (None, "", "Other")})
        c["owned"] = db.owned(c["name"])
    if any(not c.get("uid") for c in cards):
        learn_cards([c["name"] for c in cards if not c.get("uid")])
    return {**public_deck(d), "cards": cards, "suggestions": suggestions(deck_id, cards), "versions": versions,
            "stats": {**summarize(played), "by_players": by_players(played), "stand_ins": stand_ins(played)},
            "runs": [public_run(r) for r in db.all("SELECT * FROM runs WHERE deck_id=? ORDER BY id DESC", deck_id)]}


@app.delete("/api/decks/{deck_id}")
def delete_deck(deck_id: int):
    d = need(db.one("SELECT * FROM decks WHERE id=?", deck_id))
    for r in db.all("SELECT id FROM runs WHERE deck_id=? AND status IN('preparing','running')", deck_id):
        runner.stop(r["id"])
    if d["source"] == "archidekt":
        sync.drop(d["source_id"])
    db.run("UPDATE decks SET archived=1 WHERE id=?", deck_id)
    return {"ok": True}


class Bracket(BaseModel):
    bracket: int | None = Field(None, ge=1, le=5)


@app.put("/api/decks/{deck_id}/bracket")
def set_bracket(deck_id: int, body: Bracket):
    need(db.one("SELECT id FROM decks WHERE id=?", deck_id))
    db.run("UPDATE decks SET my_bracket=? WHERE id=?", body.bracket, deck_id)
    return {"ok": True}


class Verdict(BaseModel):
    status: Literal["open", "accepted", "dismissed"]


@app.post("/api/suggestions/{suggestion_id}")
def judge(suggestion_id: int, body: Verdict):
    need(db.one("SELECT id FROM suggestions WHERE id=?", suggestion_id))
    db.run("UPDATE suggestions SET status=? WHERE id=?", body.status, suggestion_id)
    return {"ok": True}


class Say(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)


@app.get("/api/decks/{deck_id}/chat")
def chat(deck_id: int):
    return agent.view(deck_id)


@app.post("/api/decks/{deck_id}/chat", status_code=202)
def say(deck_id: int, body: Say):
    need(db.one("SELECT id FROM decks WHERE id=?", deck_id))
    agent.send(deck_id, body.text)
    return {"ok": True}


class Model(BaseModel):
    model: str


@app.put("/api/chat/model")
def choose_model(body: Model):
    if body.model not in MODELS:
        raise dk.DeckError("The chat does not offer that model")
    db.set_setting("agent_model", body.model)
    return {"ok": True}


@app.post("/api/decks/{deck_id}/chat/stop")
def stop_chat(deck_id: int):
    agent.stop(deck_id)
    return {"ok": True}


@app.post("/api/decks/{deck_id}/chat/new")
def new_chat(deck_id: int):
    agent.new_chat(deck_id)
    return {"ok": True}


@app.get("/api/card")
def card(name: str):
    info = db.card(name)
    if not info:
        db.save_cards(dk.lookup_cards([name]))
        info = db.card(name)
    return {**need(info), "owned": db.owned(name), "owners": db.owners(name)}


def public_run(r):
    counts = {c["status"]: c["n"] for c in
              db.all("SELECT status, COUNT(*) n FROM games WHERE run_id=? GROUP BY status", r["id"])}
    s = summarize(db.all("SELECT status, hero, result FROM games WHERE run_id=?", r["id"]))
    return {**{k: r[k] for k in ("id", "deck_id", "created", "games", "ai", "opponent_ai", "status", "note", "seed")},
            "opponents": json.loads(r["opponents"]), "finished": counts.get("done", 0) + counts.get("failed", 0),
            "failed": counts.get("failed", 0), "wins": s["wins"], "win_rate": s["win_rate"]}


class NewRun(BaseModel):
    deck_id: int
    games: int = Field(20, ge=1, le=1000)
    ai: str = Field(min_length=1, max_length=60)
    opponent_ai: str = Field(min_length=1, max_length=60)
    opponents: list[int] = []       # empty: random EDHREC decks
    bracket: int | None = Field(None, ge=1, le=5)   # of random opponents
    substitute: bool = False
    seed: int | None = Field(None, ge=1, lt=2**31)


@app.post("/api/runs", status_code=201)
def new_run(body: NewRun):
    d = need(db.one("SELECT * FROM decks WHERE id=?", body.deck_id))
    bad = dk.problems(db.cards(d["snapshot"]))
    if bad:
        raise dk.DeckError(bad[0])
    if len(body.opponents) not in (0, 3):
        raise dk.DeckError("Pick three opponents")
    for i in body.opponents:
        need(db.one("SELECT id FROM decks WHERE id=?", i))
    spec = {"mode": "decks" if body.opponents else "random", "deck_ids": body.opponents,
            "bracket": None if body.opponents else body.bracket}
    run_id = db.run(
        "INSERT INTO runs(deck_id,snapshot,created,games,ai,opponent_ai,opponents,seed,substitute,status)"
        " VALUES(?,?,?,?,?,?,?,?,?,'preparing')", d["id"], d["snapshot"], time.time(), body.games, body.ai,
        body.opponent_ai, json.dumps(spec), body.seed or random.randrange(1, 2**31), int(body.substitute))
    runner.wake.set()
    return {"id": run_id}


@app.get("/api/runs/{run_id}")
def get_run(run_id: int):
    r = need(db.one("SELECT * FROM runs WHERE id=?", run_id))
    games, levels = [], library.levels()
    for g in db.all("SELECT id,idx,seed,hero,seats,status,result,error,log IS NOT NULL has_log FROM games"
                    " WHERE run_id=? ORDER BY idx", run_id):
        g["seats"] = [{"name": s["name"], "ai": s["ai"], "bracket": s.get("bracket")} for s in json.loads(g["seats"])]
        g["result"] = json.loads(g["result"]) if g["result"] else None
        g["replay"] = matches.replay_path(g).exists()
        g["play"] = levels.get(f"forge:{g['id']}-{g['seed']}")
        games.append(g)
    return {**public_run(r), "game_list": games}


@app.post("/api/runs/{run_id}/stop")
def stop_run(run_id: int):
    need(db.one("SELECT id FROM runs WHERE id=?", run_id))
    runner.stop(run_id)
    return {"ok": True}


@app.delete("/api/runs/{run_id}")
def delete_run(run_id: int):
    need(db.one("SELECT id FROM runs WHERE id=?", run_id))
    runner.stop(run_id)
    matches.forget(db.all("SELECT id, seed FROM games WHERE run_id=?", run_id))
    db.run("DELETE FROM runs WHERE id=?", run_id)
    return {"ok": True}


@app.get("/api/games/{game_id}/log", response_class=PlainTextResponse)
def game_log(game_id: int):
    return need(db.one("SELECT log FROM games WHERE id=?", game_id))["log"] or "No log was kept for this game."


@app.get("/api/matches")
def list_matches(q: str = "", source: str = "", offset: int = 0, limit: int = 40, play: int | None = None):
    return matches.list(q, source, max(0, offset), min(max(1, limit), 100), play)


@app.get("/api/matches/{match_id}")
def get_match(match_id: str, told: bool = False):
    try:
        return need(matches.get(match_id, told))
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        logging.exception("match %s", match_id)
        raise HTTPException(422, "This match can't be read") from None


class Names(BaseModel):
    names: list[str] = Field(max_length=2000)


@app.post("/api/pictures")
def pictures(body: Names):
    """Picture ids by card name. Names seen for the first time are looked up in the background: ask again for those."""
    found = {n: db.card(n) for n in dict.fromkeys(body.names)}
    missing = [n for n, c in found.items() if not c]
    learn_cards(missing)
    return {"uids": {n: c["uid"] for n, c in found.items() if c}}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")
