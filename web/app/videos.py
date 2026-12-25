"""Turns creators' videos and uploaded transcripts into short, checked Commander game logs.

A game that does not pass is read once more, in parts, see reconstruct.py. One thread lists the channels, fetches the transcripts of their games and uploads finished ones to GitHub. Another has the AI model reduce
each transcript to the game, verifies and tags it.
Finished games are JSON files in `matches/`, next to the database; doubtful ones wait in `review/`. Full transcripts never leave the PC.
"""
import base64
import binascii
import difflib
import hashlib
import html
import io
import json
import logging
import os
import re
import threading
import time
import unicodedata
import zipfile
from datetime import date
from pathlib import Path
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import corrections, decks as dk, judge, reconstruct, stack
from .llm import Blocked, Broken, Later, Problem, Slow, renewal
from .prompts import Prompts, fill

log = logging.getLogger("videos")

SHORTEST = 20 * 60      # seconds. No game of four players is shorter
GITHUB = "https://api.github.com"
FOLDER = "dataset/games/youtube"
VIDEO = re.compile(r"(?:v=|youtu\.be/|/live/|/shorts/|/embed/|^)([\w-]{11})(?:[?&#/]|$)")
TERMS = (r"\b(commander|mulligan|my turn|your turn|untap|battlefield|graveyard|combat|landfall|mana|creatures?|library"
         r"|comandantes?|mi turno|tu turno|enderezo|giro|girad[ao]s?|criaturas?|cementerio|campo de batalla|biblioteca|combate|maná|tierras?|hechizos?|contadores|ataco|bloqueo|robo)\b")
SERIES = ["shuffle up", "game knights", "extra turns", "commander at home", "commander clash", "commander ep"]      # surely games, when no word speaks against it: they go first
ZONES = ["library", "hand", "stack", "battlefield", "graveyard", "exile", "command", "none"]
ACTIONS = ["land", "cast", "ability", "attack", "block", "other"]


def obj(**props):
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


TEXT, FLAG, NUMBER = {"type": "string"}, {"type": "boolean"}, {"type": "integer"}
ZONE = {"type": "string", "enum": ZONES}
SCHEMA = obj(
    is_commander_game=FLAG, why=TEXT, winner=TEXT, turns=NUMBER,
    players={"type": "array", "items": obj(name=TEXT, commander={"type": "array", "items": TEXT})},
    plays={"type": "array", "items": obj(turn=NUMBER, seat=TEXT, action={"type": "string", "enum": ACTIONS},
                                         cards={"type": "array", "items": TEXT}, text=TEXT, sure=FLAG,
                                         changes={"type": "array", "items": obj(
                                             seat=TEXT, card=TEXT, count=NUMBER, **{"from": ZONE, "to": ZONE}, token=FLAG, controller=TEXT)},
                                         life={"type": "array", "items": obj(seat=TEXT, life=NUMBER)})},
    eliminated={"type": "array", "items": obj(seat=TEXT, turn=NUMBER)})


# ---------- 1. Videos and transcripts

# Each service has a free allowance. They are used in this order, and the next one takes over when one runs out.
# A method answers None when the video or channel has nothing to give, and raises Spent when the service can't be used now.

class Spent(Exception):
    """This service cannot be used for a while: `wait` seconds, and longer each time it happens again."""
    def __init__(self, text, wait=6 * 3600):
        super().__init__(text)
        self.wait = wait


class Refused(Spent):
    """YouTube refused the service this video. That says nothing about whether it has a transcript."""


SHORT = 600      # seconds until a service that was slow or out of order is asked again


def lines(rows):
    """(second, text) as lines that begin with their time."""
    return "\n".join(f"[{int(t) // 60}:{int(t) % 60:02}] {x}" for t, x in rows)


class ContentAPI:
    """A transcript in the video's own language is 1 request."""
    label, site, free = "ContentAPI", "https://getcontentapi.com", "5,000 a month"

    def __init__(self, key):
        self.key = key

    def transcript(self, vid):
        data = fetch("https://api.getcontentapi.com/api/v1/youtube/transcript", {"url": watch(vid)}, {"Authorization": f"Bearer {self.key}"})
        data = data and (data.get("data") or data)
        return data and {"text": lines((t.get("start") or 0, t["text"]) for t in data.get("transcript") or []) or data.get("content"),
                         "title": data.get("title"), "channel": data.get("channel")}


class TranscriptAPI:
    """The API of youtubetotranscript.com. A transcript or a page of a channel is 1 credit, a channel's newest 15 videos are free."""
    label, site, free = "TranscriptAPI", "https://transcriptapi.com", "100 once"

    def __init__(self, key):
        self.key = key

    def get(self, path, **params):
        return fetch(f"https://transcriptapi.com/api/v2/youtube/{path}", params, {"Authorization": f"Bearer {self.key}"})

    def latest(self, channel):
        data = self.get("channel/latest", channel=channel)
        return data and [{"id": v["videoId"], "title": v["title"], "channel": v.get("author"), "published": v.get("published"),
                          "description": v.get("description")} for v in data["results"]]

    def page(self, channel, token):
        """About 100 videos, newest first, and the mark of the next page."""
        data = self.get("channel/videos", **({"continuation": token} if token else {"channel": channel}))
        return data and ([{"id": v["videoId"], "title": v.get("title"), "seconds": seconds(v.get("lengthText"))} for v in data.get("results") or []],
                         data.get("has_more") and (data.get("continuation_token") or data.get("continuation")) or None)

    def transcript(self, vid):
        """The text and what else came with it."""
        data = self.get("transcript", video_url=vid, format="text", include_timestamp="true", send_metadata="true")
        meta = data and data.get("metadata") or {}
        return data and {"text": data.get("transcript"), "title": meta.get("title"), "channel": meta.get("author_name")}


class Supadata:
    """A transcript, a video's description and a channel's list are 1 credit each."""
    label, site, free = "Supadata", "https://supadata.ai", "100 a month"

    def __init__(self, key):
        self.key = key

    def get(self, path, **params):
        return fetch(f"https://api.supadata.ai/v1/{path}", params, {"x-api-key": self.key}, nothing=(206, 400, 403, 404, 422))

    def page(self, channel, token):
        """The whole channel for 1 credit, but without titles."""
        data = self.get("youtube/channel/videos", id=channel, limit=5000, type="video")
        return data and ([{"id": i} for i in data["videoIds"]], None)

    def credits(self):
        data = self.get("me")
        return data and {"left": data["maxCredits"] - data["usedCredits"], "of": data["maxCredits"]}

    def details(self, vid):
        data = self.get("metadata", url=watch(vid))
        return data and {"title": data.get("title"), "description": data.get("description"), "published": data.get("createdAt"),
                         "channel": (data.get("author") or {}).get("displayName")}

    def transcript(self, vid):
        # native: only captions that exist. Having them made costs 2 credits a minute.
        data = self.get("transcript", url=watch(vid), text="true", mode="native")
        job = (data or {}).get("jobId")
        for _ in range(120 if job else 0):
            time.sleep(2)
            data = self.get(f"transcript/{job}")
            if not data or data.get("status") not in ("queued", "active"): break
        return data and {"text": data.get("content")}


class ScrapeCreators:
    """A transcript, a video's description and a channel's list are 1 credit each."""
    label, site, free = "ScrapeCreators", "https://scrapecreators.com", "100 once"

    def __init__(self, key):
        self.key = key

    def get(self, path, **params):
        return fetch(f"https://api.scrapecreators.com/v1/youtube/{path}", params, {"x-api-key": self.key})

    def credits(self):
        data = fetch("https://api.scrapecreators.com/v1/account/credit-balance", {}, {"x-api-key": self.key})
        return data and {"left": data["creditCount"]}

    def page(self, channel, token):
        """About 30 videos, newest first, and the mark of the next page."""
        known = re.search(r"\bUC[\w-]{22}\b", channel)
        who = {"channelId": known[0]} if known else {"handle": re.split(r"[/?]", channel.split("@")[-1])[0]}
        data = self.get("channel-videos", sort="latest", **who, **({"continuationToken": token} if token else {}))
        return data and ([{"id": v["id"], "title": v.get("title"), "channel": (v.get("channel") or {}).get("title"), "published": v.get("publishedTime"),
                           "seconds": v.get("lengthSeconds") or seconds(v.get("lengthText"))} for v in data.get("videos") or []],
                         data.get("continuationToken") or None)

    def details(self, vid):
        data = self.get("video", url=watch(vid))
        return data and {"title": data.get("title"), "description": data.get("description"), "published": data.get("publishDate"),
                         "channel": (data.get("channel") or {}).get("title")}

    def transcript(self, vid):
        data = self.get("video/transcript", url=watch(vid))
        return data and {"text": "\n".join(f"[{t.get('startTimeText') or ''}] {t['text']}" for t in data.get("transcript") or [])}


class SerpApi:
    """A transcript is 1 search. Without an English one it gives the video's own, so Spanish videos work too."""
    label, site, free = "SerpApi", "https://serpapi.com", "250 a month"

    def __init__(self, key):
        self.key = key

    def credits(self):
        data = fetch("https://serpapi.com/account.json", {"api_key": self.key}, {})
        return data and {"left": data["total_searches_left"], "of": data["searches_per_month"]}

    def transcript(self, vid):
        data = fetch("https://serpapi.com/search.json", {"engine": "youtube_video_transcript", "v": vid, "api_key": self.key}, {})
        if not data or data.get("transcript"): return data and {"text": lines((t.get("start_ms", 0) / 1000, t["snippet"]) for t in data["transcript"] if t.get("snippet"))}
        why = data.get("error") or ""
        if why and not re.search("any results|no transcript", why, re.I): raise Spent(f"answered: {why[:200]}", SHORT)
        return None


class Apify:
    """The actor om_kh/youtube-channel-transcripts, about $0.005 per transcript. It can't list a channel without fetching every transcript."""
    label, site, free = "Apify", "https://apify.com/om_kh/youtube-channel-transcripts", "$5 of use a month"

    def __init__(self, key):
        self.key = key

    def credits(self):
        data = fetch("https://api.apify.com/v2/users/me/limits", {}, {"Authorization": f"Bearer {self.key}"})
        if not data: return None
        data = data["data"]
        most = data["limits"]["maxMonthlyUsageUsd"]
        return {"left": round(max(0, most - data["current"]["monthlyUsageUsd"]), 2), "of": most, "dollars": True, "renews": data["monthlyUsageCycle"]["endAt"][:10]}

    def get(self, path, body=None, **params):
        return fetch(f"https://api.apify.com/v2/{path}", params, {"Authorization": f"Bearer {self.key}"}, body, tries=1 if body else 3)

    def transcript(self, vid):
        """Starts a run and asks how it is until it is done. One long request could hang, and asking it again would start and pay another run."""
        run = self.get("actors/om_kh~youtube-channel-transcripts/runs", {"sources": [watch(vid)], "maxVideos": 1, "includeSegments": False},
                       maxTotalChargeUsd=0.1, timeout=240, waitForFinish=30)
        until = time.time() + 300
        while run and run["data"]["status"] in ("READY", "RUNNING") and time.time() < until:
            time.sleep(1)
            run = self.get(f"actor-runs/{run['data']['id']}", waitForFinish=30)
        if not run: raise Spent("did not start", SHORT)
        run = run["data"]
        for r in self.get(f"datasets/{run['defaultDatasetId']}/items") or []:
            if r.get("text"):
                return {"title": r.get("title"), "channel": r.get("channel"), "published": r.get("published_at"), "text": r["text"], "description": r.get("description")}
        if run["status"] != "SUCCEEDED": raise Spent(f"did not finish ({run['status'].lower()}{': ' + run['statusMessage'] if run.get('statusMessage') else ''})", SHORT)
        summary = self.get(f"key-value-stores/{run['defaultKeyValueStoreId']}/records/RUN_SUMMARY.json") or {}
        why = json.dumps(summary)
        log.warning("Apify has no transcript of %s: %s", vid, why[:1500])
        errors = [e for e in summary.get("source_errors") or [] if isinstance(e, dict)]
        said = "; ".join(dict.fromkeys(str(e.get("detail") or e.get("code") or "") for e in errors))[:200]
        if re.search("SOURCE_UNAVAILABLE|LOGIN_REQUIRED|not a bot|BLOCKED|RATE_LIMIT", why): raise Refused(f"was refused by YouTube: {said or 'no detail given'}", SHORT)
        if re.search("NO_TRANSCRIPT|VIDEO_UNAVAILABLE", why): return None
        raise Spent(f"gave no transcript: {said}" if said else "gave no transcript and no reason", SHORT)


# ContentAPI has by far the most to give, so it goes first and saves the others for what only they can do: listing channels, and a second opinion
SERVICES = {"contentapi": ContentAPI, "transcriptapi": TranscriptAPI, "supadata": Supadata, "scrapecreators": ScrapeCreators, "serpapi": SerpApi, "apify": Apify}
LISTERS = ("transcriptapi", "scrapecreators", "supadata")      # who can list a channel. The ones that give titles go first


def seconds(text):
    """1:02:03 as a number, None when it isn't a length."""
    if not re.fullmatch(r"\d+(:\d\d){1,2}", text or ""): return None
    total = 0
    for part in text.split(":"): total = total * 60 + int(part)
    return total


def watch(vid):
    return f"https://www.youtube.com/watch?v={vid}"


def within(limit, call):
    """The answer of a call, or Spent when it takes longer. The timeouts of httpx are per read, so a server that sends a byte now and then could hold it forever."""
    box = []

    def work():
        try: box.append((call(), None))
        except BaseException as e: box.append((None, e))
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(limit)
    if not box: raise Spent("took too long", SHORT)
    if box[0][1]: raise box[0][1]
    return box[0][0]


def fetch(url, params, headers, body=None, nothing=(400, 404, 422), tries=3):
    """The JSON answer, or None for the statuses that mean there is nothing."""
    for attempt in range(tries):
        last = attempt == tries - 1
        try:
            r = within(120, lambda: httpx.get(url, params=params, timeout=60, headers=headers) if body is None else httpx.post(url, params=params, json=body, timeout=60, headers=headers))
        except httpx.HTTPError as e:
            if last: raise Spent("not reachable", SHORT) from e
            time.sleep(2 ** attempt)
            continue
        if r.status_code in (200, 201, 202): return r.json()
        if r.status_code in nothing: return None
        if r.status_code == 401: raise Spent("does not accept its key")
        if r.status_code == 402: raise Spent("has no free credits left")
        if r.status_code not in (408, 429, 500, 502, 503) or last: break
        wait = r.headers.get("Retry-After", "")
        time.sleep(min(int(wait), 30) if wait.isdigit() else 2 ** (attempt + 1))
    if r.status_code in (403, 429): raise Spent("has reached its limit")
    raise Spent("took too long" if r.status_code == 408 else f"answered with error {r.status_code}", SHORT)


def looks_like_game(text, title=""):
    """A cheap first filter, so the model only reads videos that are full of game talk, in English or Spanish."""
    return len(text) > 15000 and (has_word(SERIES, title) or len(re.findall(TERMS, text, re.I)) * 1000 / len(text) > 0.7)


def bare(text):
    """Without accents, because titles in capitals often lack them."""
    return "".join(c for c in unicodedata.normalize("NFD", text.replace("’", "'")) if not unicodedata.combining(c))


def has_word(words, title):
    """Whether one of the words is in the title, also as a plural and without its accents. A # stands for a number, as in "command zone #"."""
    title = bare(title)
    return any(re.search(r"(?<!\w)" + re.escape(bare(w)).replace(r"\#", r"#?\d+") + r"(?:e?s)?(?!\w)", title, re.I) for w in words)


def promising(video, c):
    """Whether the title and length suggest a game, so that credits aren't spent on the rest. Without a title nobody can tell."""
    if video["seconds"] and video["seconds"] < SHORTEST: return False
    return not video["title"] or has_word(c["title_words"], video["title"]) and not has_word(c["title_skip"], video["title"])


def read_upload(name, data):
    """The text of an uploaded .txt, .srt, .vtt or .docx."""
    if name.lower().endswith(".docx"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z, z.open("word/document.xml") as f:
                xml = f.read(30_000_000).decode("utf-8", "replace")
        except (zipfile.BadZipFile, KeyError) as e:
            raise dk.DeckError("That Word file cannot be read") from e
        return html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"</w:p>|<w:br/>", "\n", xml))).strip()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "cp1252", "replace")
    if "\0" in text:
        raise dk.DeckError("Upload the transcript as a .txt, .srt, .vtt or .docx file")
    if name.lower().endswith((".srt", ".vtt")):
        text = re.sub(r"^(\d+|WEBVTT.*|.*-->.*)$\n?", "", text, flags=re.M)
    return text.strip()


# ---------- 2. Decklists

def linked_decks(text):
    found = []
    for deck_id in dict.fromkeys(re.findall(r"archidekt\.com/(?:api/)?decks/(\d+)", text)):
        try:
            found.append(dk.archidekt_deck(deck_id))
        except dk.DeckError as e:
            log.warning("linked deck left out: %s", e)
    return found[:12]


def commander_names(deck):
    return [c["name"] for c in deck["cards"] if c["commander"]]


def plain(name):
    return re.sub(r"[^a-z0-9 ]", "", name.split(" // ")[0].lower())


def match_deck(player, decks):
    want = {plain(c) for c in player["commander"]}
    return next((d for d in decks if want & {plain(c) for c in commander_names(d)}), None)


# ---------- 3. Reduce the transcript to the game

def material(video, text, decks):
    """What the prompts get of a video, by the names of their placeholders."""
    lists = "\n\n".join(f"Deck of {' + '.join(commander_names(d))} ({d['name']}):\n" + "; ".join(c["name"] for c in d["cards"]) for d in decks)
    return {"title": video["title"], "description": video["description"], "decklists": lists or "none linked", "transcript": text}


# ---------- 4. Verify

MOST_EMPTY = 0.15       # of the turns. A turn without any play happens, but not often: more means that the video or the AI left much out

def verify(game, decks, min_plays=30, min_ok=0.9):
    """Check the log against the decklists and the rules it must obey. Marks each play, returns the summary."""
    names = [p["name"] for p in game["players"]]
    by_seat = {p["name"]: match_deck(p, decks) for p in game["players"]}
    held = {n: {f for c in d["cards"] for f in dk.faces(c["name"])} for n, d in by_seat.items() if d}
    part = {n for n, d in by_seat.items() if d and sum(c["qty"] for c in d["cards"]) < 95}      # lists that somebody never finished prove little
    unlisted = {c for p in game["plays"] for c in p["cards"] if p["seat"] not in held or p["seat"] in part and plain(c) not in held[p["seat"]]} | \
               {c for p in game["players"] for c in p["commander"]}
    real = {f: c for c in dk.lookup_cards(sorted(unlisted)) for f in dk.faces(c["name"])} if unlisted else {}
    for p in game["players"]: p["commander"] = [real[plain(c)]["name"] if plain(c) in real and plain(real[plain(c)]["name"]) != plain(c) else c for c in p["commander"]]      # its other side was named
    real_names(game, sorted(c for c in unlisted if c and plain(c) not in real), real)
    identity = {p["name"]: set("".join(real.get(plain(c), {}).get("colors", "") for c in p["commander"])) for p in game["players"]}
    problems, counts, last, out = [], {"ok": 0, "failed": 0}, 0, {}
    for e in game["eliminated"]: out[e["seat"]] = e["turn"]
    for play in game["plays"]:
        play.pop("issues", None)      # from before a correction
        deck, issues, strangers, fixed = by_seat.get(play["seat"]), [], [], {}
        if play["seat"] not in names: issues.append("unknown player")
        if play["turn"] < last: issues.append("out of order")
        last = max(last, play["turn"])
        if play["turn"] > out.get(play["seat"], 10 ** 6): issues.append("player was already out")
        for i, card in enumerate(play["cards"]):
            mine = held.get(play["seat"], set())
            if card.endswith(" Token") or plain(card) in mine: continue
            close = difflib.get_close_matches(plain(card), mine, 1, 0.88)
            if close:
                play["cards"][i] = fixed[card] = next(f for c in deck["cards"] for f in [c["name"], *c["name"].split(" // ")] if plain(f) == close[0])
                continue
            # Creatures get stolen and copied, so another player's card may attack.
            if play["action"] not in ("land", "cast") and any(plain(card) in cards for cards in held.values()): continue
            if deck and play["seat"] not in part:
                strangers.append(f"{card} is not in this deck")
                continue
            info = real.get(plain(card))
            if not info: strangers.append(f"{card} is not a card")
            elif identity.get(play["seat"]) and not set(info["colors"]) <= identity[play["seat"]]:
                strangers.append(f"{card} does not fit the commander's colors")
        complete_changes(play, names, fixed, {**real, **({f: c for c in deck["cards"] for f in dk.faces(c["name"])} if deck else {})})
        if issues or strangers: play["issues"] = issues + strangers
        # A creature that attacks can be a token, a copy or stolen, so a card from outside the deck only counts against lands and spells.
        if issues or strangers and play["action"] in ("land", "cast"): counts["failed"] += 1
        else: counts["ok"] += 1
    if not 3 <= len(names) <= 6: problems.append(f"{len(names)} players")
    problems += [f"commander not found: {c}" for p in game["players"] for c in p["commander"] or ["(none)"] if plain(c) not in real]
    if game["winner"] not in names: problems.append("winner unclear")
    elif game["winner"] in out: problems.append("the winner is also listed as eliminated")
    heard = [p for p in game["plays"] if not p.get("basis")]      # what was only deduced must not make a game look complete
    if len(heard) < min_plays: problems.append(f"only {len(heard)} plays")
    turns = max([game["turns"], *(p["turn"] for p in game["plays"])])
    empty = turns - len({p["turn"] for p in heard})
    if empty > max(2, turns * MOST_EMPTY): problems.append(f"{empty} of {turns} turns have no play")
    share = counts["ok"] / max(1, len(game["plays"]))
    if share < min_ok: problems.append(f"only {share:.0%} of the plays pass")
    return {"status": "needs review" if problems else "verified", "plays_ok": round(share, 3), "problems": problems,
            "decklists": sum(bool(d) for d in by_seat.values())}, by_seat


def real_names(game, names, real):
    """Some cards were printed with another name, such as Zangief, the Red Cyclone for Maarika, Brutal Gladiator. The search knows both, so the
    game gets the real one, which the judge and Forge need."""
    new = {}
    for name in [n for n in names if not n.endswith(" Token")][:12]:
        found = dk.lookup_cards([name])
        if len(found) == 1 and plain(found[0]["name"]) != plain(name): new[name], real[plain(found[0]["name"])] = found[0]["name"], found[0]
    if not new: return
    for p in game["players"]: p["commander"] = [new.get(c, c) for c in p["commander"]]
    for p in game["plays"]:
        p["cards"] = [new.get(c, c) for c in p["cards"]]
        for c in p.get("changes") or []: c["card"] = new.get(c["card"], c["card"])


def complete_changes(play, names, fixed, known):
    """Tidies where the cards went, and adds the obvious move of a land or spell when the model left it out."""
    rows = [c for c in play.get("changes") or [] if c["seat"] in names and c["from"] != c["to"] and c["count"] > 0]
    for c in rows:
        c["card"] = fixed.get(c["card"], c["card"])
        c["controller"] = c["controller"] if c["controller"] in names and c["controller"] != c["seat"] else ""
    if play["action"] in ("land", "cast") and play["seat"] in names:
        moved = {plain(c["card"]) for c in rows}
        for card in play["cards"]:
            if plain(card) not in moved:
                info = known.get(plain(card)) or {}
                to = "graveyard" if play["action"] == "cast" and info.get("type") in ("Instant", "Sorcery") else "battlefield"
                if info.get("layout") == "adventure" and plain(info["name"]) != plain(card): to = "exile"      # the spell half of a creature
                rows.insert(0, {"seat": play["seat"], "card": card, "count": 1, "from": "hand", "to": to,
                                "token": False, "controller": ""})
    play["changes"] = rows
    play["life"] = [x for x in play.get("life") or [] if x["seat"] in names]


# ---------- 5. Tags

def tags(video, game, by_seat):
    decks = []
    for p in game["players"]:
        deck = by_seat[p["name"]]
        row = {"player": p["name"], "commander": p["commander"], "bracket": None, "bracket_from": "unknown"}
        if deck:
            row["decklist"] = f"https://archidekt.com/decks/{deck['source_id']}"
            row["bracket"], row["bracket_from"] = deck["bracket"], "creator"
            if not deck["bracket"]:   # the lowest bracket its Game Changers allow
                row["bracket"], row["bracket_from"] = dk.estimate_bracket(deck["cards"]), "estimated minimum"
        decks.append(row)
    return {"source": {"site": "youtube" if video["url"] else "upload", "channel": video["channel"], "title": video["title"], "published": video["published"],
                       "url": video["url"]}, "decks": decks}


# ---------- 6. Settings

# Chosen on 2026-12-24 with the titles of 3,800 real videos. "Booster", "banned", "upgrade" and "secret lair" alone would rule out real games.
SKIP = ["command zone #", "cz #", "the command zone |", "command zone live", "roundtable", "deck talk", "behind the scenes", "behind-the-scenes", "game show", "yule log",
        "podcast", "debate", "interview", "q&a", "explained", "tier list", "deck tech", "deck reveal", "set review", "review", "preview card", "unboxing", "spoiler",
        "upgrade guide", "how to", "tips", "top 5", "top 10", "top ten", "most powerful new", "most powerful planeswalker", "best new", "most expensive", "reprint",
        "buy", "worth it", "product", "secret lair drop", "new secret lair", "booster box", "booster pack", "what went wrong", "what's wrong", "problem", "ban list",
        "commander bans", "should be banned", "unban", "bracket system",
        "standard", "modern gameplay", "in modern", "modern discard", "pioneer", "legacy", "premodern", "pauper", "power cube", "peasant cube", "proliferate cube",
        "canadian highlander", "dandân", "riftbound", "flesh and blood", "yugioh gameplay", "red dragon inn", "análisis"]
# Chosen on 2026-12-25 with the 358 titles of @Infrecuentes. Its casual games are called "¿Unos cartones?", which YouTube translates in some titles.
SPANISH = ["comandante", "unos cartones", "some cardboard boxes", "a few rounds", "primera partida"]
SPANISH_SKIP = ["analizamos", "deck analysis", "precon analysis", "decktech", "infreprecon", "formatos", "transformamos", "abrimos", "abriendo", "sobres de", "unboxeo",
                "¿cómo", "cómo jugar", "cómo construir", "cómo montar", "cómo hacer", "cómo mejorar", "cómo funciona", "cómo escoger", "¿qué es", "¿qué son", "¿cuál", "aprende a jugar",
                "guía de", "guía para", "consejos", "trucos", "noticias", "mejores cartas", "mejores comandantes", "mejores mazos", "cartas que", "cambios para", "mejoras para", "mejorando",
                "reseña", "opinión", "entrevista", "tertulia", "directo de preguntas", "lista de baneos", "lista de prohibidas", "baneos", "lore",
                "1vs1", "1 vs 1", "1v1", "oathbreaker", "gigante de dos cabezas", "gigante de 2 cabezas", "estándar"]
SKIP += SPANISH_SKIP
FIRST_SKIP = ["deck tech", "top 5", "top 10", "top ten", "upgrade", "unboxing", "set review", "spoiler", "podcast", "how to build", "ban list", "banned"]      # until then
TOO_BROAD = ("booster", "banned", "upgrade", "secret lair")
DEFAULTS = {"channels": ["@TolarianCommunityCollege"], "limit": 5, "daily": False,
            "title_words": ["commander", "edh", "cedh", "game knights", "shuffle up", *SPANISH],
            "title_skip": SKIP,
            "min_plays": 30, "min_ok": 90, "rebuilds": 20, "parallel": 4,
            "github_repo": "guillemgracia/commander-playtester", "github_branch": "main", "github_upload": True}
SECRETS = {"contentapi_key": "CONTENTAPI_KEY", "serpapi_key": "SERPAPI_KEY", "transcriptapi_key": "TRANSCRIPT_API_KEY", "supadata_key": "SUPADATA_API_KEY",
           "scrapecreators_key": "SCRAPECREATORS_API_KEY", "apify_key": "APIFY_TOKEN",
           "github_token": "GITHUB_TOKEN"}
VARIABLES = {"channels": "VIDEO_CHANNELS", "limit": "VIDEO_LIMIT", "daily": "VIDEO_DAILY", "title_words": "VIDEO_TITLE_WORDS", "title_skip": "VIDEO_TITLE_SKIP",
             "min_plays": "VIDEO_MIN_PLAYS", "min_ok": "VIDEO_MIN_OK", "rebuilds": "VIDEO_REBUILDS", "parallel": "VIDEO_PARALLEL",
             "github_repo": "GITHUB_REPO", "github_branch": "GITHUB_BRANCH", "github_upload": "GITHUB_UPLOAD"}


LISTS = ("channels", "title_words", "title_skip")
MOST_PARALLEL = 10
STAGES = ("read", "check", "rebuild")      # what is done with a transcript. Each has its own threads, so none waits for another


class Config(BaseModel):
    channels: list[str] | None = Field(None, max_length=100)
    limit: int | None = Field(None, ge=1, le=100)      # games of channels the AI reads per day
    daily: bool | None = None                          # work through the channels, and look for new videos every day
    title_words: list[str] | None = Field(None, max_length=100)
    title_skip: list[str] | None = Field(None, max_length=200)
    min_plays: int | None = Field(None, ge=1, le=500)
    min_ok: int | None = Field(None, ge=0, le=100)
    rebuilds: int | None = Field(None, ge=0, le=100)   # games that did not pass and are read again in parts, per day
    parallel: int | None = Field(None, ge=1, le=MOST_PARALLEL)      # games at the same time in each stage: reading, checking and rebuilding
    github_repo: str | None = Field(None, pattern=r"^[\w.-]+/[\w.-]+$")
    github_branch: str | None = Field(None, pattern=r"^[\w./-]+$")
    github_upload: bool | None = None
    # empty removes a key saved in the app, see stack.py
    contentapi_key: str | None = Field(None, max_length=500)
    serpapi_key: str | None = Field(None, max_length=500)
    transcriptapi_key: str | None = Field(None, max_length=500)
    supadata_key: str | None = Field(None, max_length=500)
    scrapecreators_key: str | None = Field(None, max_length=500)
    apify_key: str | None = Field(None, max_length=500)
    github_token: str | None = Field(None, max_length=500)


class Hold(BaseModel):
    state: Literal["", "paused", "stopped"]


class Upload(BaseModel):
    link: str = Field("", max_length=300)
    title: str = Field("", max_length=300)
    decks: str = Field("", max_length=20_000)      # Archidekt links, or the video's description
    text: str = Field("", max_length=3_000_000)
    filename: str = Field("", max_length=300)
    file: str = Field("", max_length=30_000_000)   # base64


# ---------- 7. The queue

ACCEPTED = "Accepted by you"
# 1 when the judge lets a game pass: score 0 or 1 and nothing doubtful, or the person accepted it. 0 when not, NULL before that.
VERDICT = f"""CASE WHEN v.status='review' THEN 0 WHEN v.status='verified' THEN v.note LIKE '{ACCEPTED}%' OR COALESCE(j.score, v.score, 0) < 2 END"""
JUDGED = "videos v LEFT JOIN judgements j ON j.match_id='video:' || v.id"


BLOCKS = {"read": ("blocked", "until", "renews"), "rebuild": ("again_blocked", "again_until", "again_renews")}      # where each stage keeps why it waits, until when, and when the limit a day of the first model renews


class Verdict:
    """What the checks say about a game. The first item, `[0]`, says how bad it is: (0 when it passes, how many problems, the share of plays that are surely wrong)."""

    def __init__(self, record, findings, wrong, score, big):
        self.record, self.findings, self.wrong, self.score, self.big = record, findings, wrong, score, big
        self.tried = None       # what Forge made of it

    def __getitem__(self, _):
        check = self.record["check"]
        return int(check["status"] != "verified" or (self.score or 0) > 1), len(check["problems"]) + len(self.big), self.wrong / max(1, len(self.record["plays"]))

    def refused(self, forge):
        """With what Forge said."""
        check = self.record["check"]
        check["forge"] = forge
        if forge.get("problem"): check.update(status="needs review", problems=[*check["problems"], forge["problem"]])
        return self


SCARCE = 36 * 3600      # seconds after a limit per day in which most requests go to first readings
READINGS = 3            # requests for them, for each one that rebuilding gets
CHECKS = 1              # a new number has the games that did not pass checked again, without the AI
UNCHECKED = "Forge could not check it"


def said_by_forge(record):
    """For the note of a game that Forge could not check, although it should have."""
    return [UNCHECKED] if (record["check"].get("forge") or {}).get("checked") is False else []


class Stopped(Exception):
    """The person stopped the work in the middle of a game."""


class Videos:
    """Every channel is listed from today back to its first video. Then the transcripts of its likely games are fetched from the oldest
    to today, as fast as the free allowances last, and the AI reads them at its own pace. After that it is looked at once a day.

    Statuses: aside (its title doesn't look like a game), listed (its transcript comes next), waiting (for the AI), working, verified,
    review (doubtful), skipped (not a game, or no transcript), failed, removed.
    """

    def __init__(self, db, folder, llm, hour=5, rebuilder=None):
        self.db, self.llm, self.hour = db, llm, hour
        self.prompts = Prompts(db)
        folder = Path(folder)
        self.matches, self.review, self.texts = folder / "matches", folder / "review", folder / "transcripts"
        self.drafts = folder / "drafts"      # games the AI is still correcting, so an update of the app doesn't start them again
        self.halves = folder / "rebuilding"      # and the ones that are being read again in parts
        self.rebuilder = rebuilder       # has Forge try them
        self.work = {}                   # video -> what is done with it now: {"kind", "stage", "began", "thread"}. While a game is rebuilt its status stays as it was, so nothing is lost when that breaks off
        self.breaks = {}                 # game -> how often its answer broke off
        self.settled = {}                # games whose missing check by Forge was made up for
        self.taking = threading.RLock()  # two threads must not take the same game
        self.checking = threading.Lock() # the card service is asked by one thread at a time
        for f in (self.matches, self.review, self.texts, self.drafts, self.halves):
            f.mkdir(parents=True, exist_ok=True)
        self.stack = stack.read(SECRETS)
        self.given, self.problems = stack.settings(VARIABLES, Config, lists=LISTS)
        self.state = {"blocked": None, "until": 0, "fetch_blocked": None, "fetch_until": 0, "upload_error": None, "upload_after": 0, "again_blocked": None, "again_until": 0, "renews": None, "again_renews": None}
        self.resting = {}       # service -> (until, why)
        self.tired = {}         # service -> how often in a row it had to rest
        self.refused = set()    # videos YouTube refused to a service: others go first, because it may be only these
        self.empty_handed = {}  # service -> how many videos in a row it had no transcript of
        self.fetching = None    # (id, title) of the video whose transcript is on its way
        self.slow = {}          # "read" or "rebuild" -> (how often in a row the AI was too slow, since when)
        self.later = {}         # video -> until when it waits for a better AI model
        self.closing, self.threads = False, {}
        self.counted = {}       # service -> when its credits were last asked for
        self.asked = set()      # channels the person wants to be listed or looked at now
        self.wakes = {name: threading.Event() for name in ["fetch", *(f"{kind} {i}" for kind in STAGES for i in range(1, MOST_PARALLEL + 1))]}      # one for each thread
        db.run("UPDATE videos SET status='waiting' WHERE status='working'")
        for r in db.all("SELECT id FROM videos WHERE status='waiting'"):      # until 2026-12-24 a video waited before it had its transcript
            if not (self.texts / f"{r['id']}.txt").exists(): db.run("UPDATE videos SET status='listed', by_hand=1 WHERE id=?", r["id"])
        self.better_words()
        self.second_chance()
        self.check_again()
        self.take_back()
        self.sort()
        llm.on_change.append(self.resume)

    # ----- settings

    def config(self):
        return {**DEFAULTS, **self.db.get_setting("videos", {}), **self.given}

    def better_words(self):
        """Once each: puts the list of 2026-12-24, and then the Spanish words, in saved ones. Words the person added stay, and first ones they took out stay out."""
        done = self.db.get_setting("videos_words") or 0
        mine = self.db.get_setting("videos", {})
        if mine.get("title_skip") is not None and done < 1:
            had = [w.lower() for w in mine["title_skip"]]
            new = [w for w in SKIP if w not in FIRST_SKIP or w in had]
            new += [w for w in mine["title_skip"] if w.lower() not in (*SKIP, *TOO_BROAD)]
            mine["title_skip"] = new[:200]
        if done < 2:
            for k, more, most in (("title_words", SPANISH, 100), ("title_skip", SPANISH_SKIP, 200)):
                if mine.get(k) is not None: mine[k] = [*mine[k], *(w for w in more if w not in [x.lower() for x in mine[k]])][:most]
            if mine: self.db.set_setting("videos", mine)
        self.db.set_setting("videos_words", 2)

    def second_chance(self):
        """Once, for what went wrong on 2026-12-24: one service said "No transcript" of everything, Spanish games were not recognized,
        and games passed before their corrections, or by weaker checks. No transcript is fetched again and no game is read again."""
        if self.db.get_setting("videos_again"): return
        mine = self.db.get_setting("videos", {})
        if mine.get("title_skip") is not None and "análisis" not in mine["title_skip"]:
            self.db.set_setting("videos", {**mine, "title_skip": [*mine["title_skip"], "análisis"]})
        self.db.run("UPDATE videos SET status='listed', note=NULL WHERE status='skipped' AND note='No transcript'")
        for r in self.db.all("SELECT id, title FROM videos WHERE status='skipped' AND note='Not a Commander game'"):
            text = self.texts / f"{r['id']}.txt"
            if text.exists() and looks_like_game(text.read_text(encoding="utf-8"), r["title"]): self.db.run("UPDATE videos SET status='waiting', note=NULL WHERE id=?", r["id"])
        for r in self.db.all("SELECT id, note FROM videos WHERE status='verified' AND COALESCE(note,'') NOT LIKE ?", ACCEPTED + "%"):
            path, text = self.matches / f"{r['id']}.json", self.texts / f"{r['id']}.txt"
            if not path.exists() or not text.exists(): continue
            old = json.loads(path.read_text(encoding="utf-8"))
            self.save_draft(self.drafts / f"{r['id']}.json", {"game": self.as_game(old), "model": old["made"].partition(" with ")[2]})
            self.db.run("UPDATE videos SET status='waiting', note=NULL, uploaded=0 WHERE id=?", r["id"])
        self.db.set_setting("videos_again", 1)

    def check_again(self):
        """Once after the checks learned something: the games that didn't pass go through them again. No AI is asked."""
        if self.db.get_setting("videos_checks", 0) >= CHECKS: return
        for half in self.halves.glob("*.json"):      # begun before 2026-12-25 15:00, when no model answered even the first part. They counted all the same
            if json.loads(half.read_text(encoding="utf-8")).get("models"): continue
            half.unlink()
            if self.db.one("SELECT 1 FROM videos WHERE id=? AND again IS NULL", half.stem): self.count("videos_rebuilt", -1)
        for r in self.db.all("SELECT id, note FROM videos WHERE status='review'"):
            path, draft = self.review / f"{r['id']}.json", self.drafts / f"{r['id']}.json"
            if not path.exists() or draft.exists(): continue
            old = json.loads(path.read_text(encoding="utf-8"))
            self.save_draft(draft, {"game": self.as_game(old), "model": old["made"].partition(" with ")[2], "prompts": old.get("prompts"),
                                    "old": {"made": old["made"], "note": r["note"], "check": {k: old["check"][k] for k in ("judge", "rebuilt") if k in old["check"]}}})
            self.db.run("UPDATE videos SET status='waiting' WHERE id=?", r["id"])
        self.db.set_setting("videos_checks", CHECKS)

    def take_back(self):
        """Once, for 2026-12-25: videos that failed because a connection broke, and the ones that a single AI, perhaps a weak one, took for something else."""
        if self.db.get_setting("videos_taken_back"): return
        for r in self.db.all("SELECT id, status, note FROM videos WHERE status IN ('failed','review') AND (note LIKE '%stopped with an error:%' OR note LIKE '%broke off:%')"):
            if not (self.texts / f"{r['id']}.txt").exists(): continue
            if r["status"] == "failed": self.db.run("UPDATE videos SET status='waiting', note=NULL, again=NULL WHERE id=?", r["id"])
            else: self.db.run("UPDATE videos SET again=NULL WHERE id=? AND again='done'", r["id"])      # its rebuild broke off
        for r in self.db.all("SELECT id, title, note FROM videos WHERE status='skipped' AND note LIKE 'Not a Commander game%' AND manual=0 AND by_hand=0"):
            text = self.texts / f"{r['id']}.txt"
            if text.exists() and looks_like_game(text.read_text(encoding="utf-8"), r["title"]):
                self.db.run("UPDATE videos SET status='waiting', note=?, refuted=? WHERE id=?", self.doubted(r["note"]), renewal(), r["id"])
        self.db.set_setting("videos_taken_back", 1)

    @staticmethod
    def doubted(note):
        return f"{note}. One AI said so, so another reading decides later"

    def settle(self):
        """Forge plays every game that passed once more after an update. This looks at what it said of the ones that it could not check before."""
        if not self.rebuilder: return
        for path in self.matches.glob("*.json"):
            vid, info = path.stem, self.rebuilder.matches.rebuilt(path.stem)
            if not info or info.get("error") or not info.get("report") or info["report"]["status"] == "timeout" or info.get("stamp") != path.stat().st_mtime_ns or self.settled.get(vid) == info["stamp"]: continue
            with self.taking:
                row = self.db.one("SELECT note FROM videos WHERE id=? AND status='verified'", vid)
                record = json.loads(path.read_text(encoding="utf-8"))
                if not row or vid in self.work: continue
                if (record["check"].get("forge") or {}).get("checked") or record["check"]["status"] == "accepted by hand":
                    self.settled[vid] = info["stamp"]
                    continue
                try: said = reconstruct.forge_verdict(info, record)
                except Exception:
                    log.exception("what Forge said about %s can't be read", vid)
                    continue
                if not said["checked"]: continue
                record["check"]["forge"] = said
                note = "; ".join(x for x in (row["note"] or "").split("; ") if x != UNCHECKED)
                if said.get("problem"):
                    record["check"].update(status="needs review", problems=[*record["check"]["problems"], said["problem"]])
                    self.write(self.review / path.name, record)
                    path.unlink()
                    self.db.run("UPDATE videos SET status='review', note=? WHERE id=?", "; ".join(filter(None, [said["problem"], note])), vid)
                else:
                    self.write(path, record)
                    os.utime(path, ns=(info["stamp"], info["stamp"]))      # only the note on the check is new, so the rebuilt game still fits
                    self.db.run("UPDATE videos SET note=? WHERE id=?", note, vid)

    @staticmethod
    def as_game(record):
        """A stored game as the AI gave it."""
        return {"is_commander_game": True, "why": "", "winner": record["winner"] or "", "turns": record["turns"], "eliminated": record["eliminated"], "plays": record["plays"],
                "players": [{"name": d["player"], "commander": d["commander"]} for d in record["tags"]["decks"]]}

    def secret(self, name):
        return self.stack[name] or stack.saved(self.db, name)

    def public_config(self):
        return {**self.config(), "services": [{"key": k + "_key", "label": x.label, "site": x.site, "free": x.free} for k, x in SERVICES.items()],
                "stack": {k: VARIABLES[k] for k in self.given}, "problems": self.problems, "secrets": stack.public(self.db, self.stack, SECRETS)}

    def configure(self, body):
        given = body.model_dump(exclude_none=True)
        stack.forget(self.db, {k: given.pop(k) for k in SECRETS if k in given}, SECRETS)
        given = {k: v for k, v in given.items() if k not in self.given}
        for k in LISTS:
            if k in given: given[k] = list(dict.fromkeys(x.strip() for x in given[k] if x.strip()))
        self.db.set_setting("videos", {**self.db.get_setting("videos", {}), **given})
        self.sort()
        self.resume()

    # ----- transcript services

    def has_service(self):
        return any(self.secret(k + "_key") for k in SERVICES)

    def usable(self, name):
        return bool(self.secret(name + "_key")) and time.time() >= self.resting.get(name, (0,))[0]

    def rest(self, name, why, wait=6 * 3600):
        """Asked again after a while: allowances renew, and an answer that says there are none is free. Longer each time in a row."""
        log.warning("%s %s", SERVICES[name].label, why)
        self.tired[name] = self.tired.get(name, 0) + 1
        self.resting[name] = (time.time() + min(wait * 2 ** (self.tired[name] - 1), 6 * 3600), f"{SERVICES[name].label} {why}")

    def ask(self, what, *args, names=tuple(SERVICES)):
        """The first answer from the services that have a key, can do this and aren't spent."""
        for name in names:
            if not hasattr(SERVICES[name], what) or not self.usable(name): continue
            try:
                return getattr(SERVICES[name](self.secret(name + "_key")), what)(*args)
            except Spent as e:
                self.rest(name, e, e.wait)
        if not self.has_service(): raise Blocked("Set the key of a transcript service in Portainer")
        if what == "page" and not any(self.secret(n + "_key") for n in LISTERS):
            raise Blocked("Listing a channel needs a key of " + ", ".join(SERVICES[n].label for n in LISTERS[:-1]) + f" or {SERVICES[LISTERS[-1]].label}")
        raise Blocked("No transcript service can be used now: " + ", ".join(self.spent()))

    def ask_transcript(self, video):
        """What a service has of a video, or None. One that finds nothing may be wrong, so another has to agree before it counts.

        The ones that found nothing are kept in `empty`. A service that finds nothing time after time is out of order, and rests.
        """
        said = set((video["empty"] or "").split())
        for name, service in SERVICES.items():
            if name in said or not self.usable(name): continue
            try: got = service(self.secret(name + "_key")).transcript(video["id"])
            except Spent as e:
                if isinstance(e, Refused): self.refused.add(video["id"])
                self.rest(name, e, e.wait)
                continue
            if got and (got.get("text") or "").strip():
                self.tired.pop(name, None)
                self.empty_handed.pop(name, None)
                return got
            said.add(name)
            self.db.run("UPDATE videos SET empty=? WHERE id=?", " ".join(sorted(said)), video["id"])
            self.empty_handed[name] = self.empty_handed.get(name, 0) + 1
            if self.empty_handed[name] >= 3: self.rest(name, "found no transcript of several videos in a row", 3600)
        return None

    def agreed(self, vid):
        """Whether enough services found no transcript to believe it."""
        said = (self.db.one("SELECT empty FROM videos WHERE id=?", vid)["empty"] or "").split()
        keys = sum(bool(self.secret(n + "_key")) for n in SERVICES)
        return len(said) >= 2 or keys == 1 and len(said) == 1 and self.empty_handed.get(said[0], 0) < 3

    def spent(self):
        return [why for until, why in self.resting.values() if time.time() < until]

    def count_credits(self):
        """Asks the services that tell how much is left: every ten minutes, and ScrapeCreators, which may charge for it, once a day."""
        for name, service in SERVICES.items():
            every = 86400 if name == "scrapecreators" else 600
            known = self.db.get_setting("videos_credits", {})
            last = max(self.counted.get(name, 0), known.get(name, {}).get("at", 0))
            if not hasattr(service, "credits") or not self.secret(name + "_key") or time.time() < last + every: continue
            self.counted[name] = time.time()
            try: left = service(self.secret(name + "_key")).credits()
            except Exception as e:      # only for show: it must never stop the work
                log.warning("%s did not say its credits: %s", service.label, e)
                continue
            if left: self.db.set_setting("videos_credits", {**known, name: {**left, "at": time.time()}})

    def services(self):
        known, now = self.db.get_setting("videos_credits", {}), time.time()
        out = []
        for name, service in SERVICES.items():
            if not self.secret(name + "_key"): continue
            until, why = self.resting.get(name, (0, None))
            out.append({"label": service.label, "credits": known.get(name), "until": until if until > now else None, "why": why if until > now else None})
        return out

    def next_try(self):
        """When a service that is resting may be asked again."""
        return min((until for until, _ in self.resting.values() if until > time.time()), default=time.time() + 3600)

    def learn(self, video, facts):
        """Keeps what a service said about the video, without replacing what was known."""
        for k in ("title", "channel", "published", "description"):
            if (facts or {}).get(k) and not video[k]:
                video[k] = facts[k][:10] if k == "published" else facts[k]
                self.db.run(f"UPDATE videos SET {k}=? WHERE id=?", video[k], video["id"])

    # ----- pause and stop

    def held(self):
        """"": works. "paused": lists and fetches nothing, but the AI reads what is there. "stopped": the AI rests too. Outlasts a restart."""
        return self.db.get_setting("videos_hold", "")

    def hold(self, state):
        """What has begun is finished and kept, because it is paid for: the transcript on its way, and the answers of the AI."""
        self.db.set_setting("videos_hold", state)
        if state == "stopped": self.asked.clear()
        if not state:
            if not self.config()["daily"] and "daily" not in self.given: self.db.set_setting("videos", {**self.db.get_setting("videos", {}), "daily": True})
            self.resume()

    # ----- adding videos

    def resume(self):
        for x in (self.resting, self.tired, self.empty_handed, self.refused, self.later, self.slow): x.clear()
        self.state.update(blocked=None, until=0, fetch_blocked=None, fetch_until=0, upload_error=None, upload_after=0, again_blocked=None, again_until=0, renews=None, again_renews=None)
        self.nudge()

    def add(self, video, status, **more):
        row = {**{k: video.get(k) or "" for k in ("id", "title", "channel", "description")}, "published": (video.get("published") or "")[:10],
               "url": video.get("url"), "seconds": video.get("seconds"), "manual": 0, "added": time.time(), "status": status, **more}
        self.db.run(f"INSERT OR IGNORE INTO videos({','.join(row)}) VALUES({','.join('?' * len(row))})", *row.values())

    # ----- the channels

    def channel(self, name):
        self.db.run("INSERT OR IGNORE INTO channels(name) VALUES(?)", name)
        return self.db.one("SELECT * FROM channels WHERE name=?", name)

    def sort(self):
        """Puts the videos the AI hasn't read on the right side of the title rules, except the ones the person moved. Transcripts stay."""
        c = self.config()
        with self.db.together():
            for v in self.db.all("SELECT id, title, seconds, status FROM videos WHERE status IN ('listed','aside','waiting') AND manual=0 AND by_hand=0"):
                paid = (self.texts / f"{v['id']}.txt").exists()      # it is full of game talk, so only the words against it count
                good = not has_word(c["title_skip"], v["title"]) if paid else promising(v, c)
                if good != (v["status"] != "aside") and not (self.drafts / f"{v['id']}.json").exists():
                    self.db.run("UPDATE videos SET status=? WHERE id=? AND status=?", "listed" if good else "aside", v["id"], v["status"])

    def keep(self, channel, found, newer):
        """Stores videos that come newest first: after the ones that are known, or before them."""
        c = self.config()
        ends = self.db.one("SELECT MIN(place) low, MAX(place) high FROM videos WHERE source=?", channel)
        place = (ends["high"] or 0) + len(found) + 1 if newer else (ends["low"] or 0)
        with self.db.together():
            for v in found:
                place -= 1
                v = {**v, "title": v.get("title") or "", "seconds": v.get("seconds")}
                self.add({**v, "url": watch(v["id"])}, "listed" if promising(v, c) else "aside", source=channel, place=place)

    def known(self, channel, found):
        return any(self.db.one("SELECT 1 FROM videos WHERE id=? AND source=?", v["id"], channel) for v in found)

    def list_page(self, ch):
        """One more page of a channel, going back in time. The mark of a page works only at the service that gave it."""
        goes_on = ch["service"] and self.usable(ch["service"])
        service = ch["service"] if goes_on else next((n for n in LISTERS if self.usable(n)), None)
        token = ch["token"] if goes_on else None
        answer = self.ask("page", ch["name"], token, names=[service] if service else [])
        if answer is None:
            if token: return self.db.run("UPDATE channels SET service=NULL, token=NULL WHERE name=?", ch["name"])      # the mark is too old: from the top
            return self.done(ch["name"], "This channel was not found")
        found, after = answer
        if after == token: after = None
        self.keep(ch["name"], found, newer=False)
        self.db.run("UPDATE channels SET service=?, token=?, error=NULL WHERE name=?", service, after, ch["name"])
        if not after:
            self.db.run("UPDATE channels SET listed=1, service=NULL WHERE name=?", ch["name"])
            self.done(ch["name"])

    def look(self, channel):
        """The videos since the last look, and nothing else."""
        if self.usable("transcriptapi"):
            try:
                found = self.ask("latest", channel, names=["transcriptapi"])
                if found and self.known(channel, found):
                    self.keep(channel, [v for v in found if not self.known(channel, [v])], newer=True)
                    return self.done(channel)
            except Blocked: return      # due() says whether a look that costs a credit is worth it
        new, token, service = [], None, next((n for n in LISTERS if self.usable(n)), None)
        while True:
            answer = self.ask("page", channel, token, names=[service] if service else [])
            if answer is None: return self.done(channel, "This channel was not found")
            found, after = answer
            new += [v for v in found if not self.known(channel, [v])]
            if self.known(channel, found) or not after or after == token: break
            token = after
        self.keep(channel, new, newer=True)
        self.done(channel)

    def done(self, channel, error=None):
        self.asked.discard(channel)
        self.db.run("UPDATE channels SET checked=?, error=? WHERE name=?", time.time(), error, channel)

    def due(self, ch, c):
        """Once a day after `hour`. A look that costs a credit waits until the channel's older games have their transcripts."""
        if ch["name"] in self.asked: return True
        now, last = time.localtime(), time.localtime(ch["checked"])
        if not c["daily"] or last[:3] == now[:3] or ch["checked"] and now.tm_hour < self.hour: return False
        return not ch["listed"] or self.usable("transcriptapi") or not self.db.one("SELECT 1 FROM videos WHERE source=? AND status='listed'", ch["name"])

    def list_channels(self, c):
        """One request for one channel. Returns whether there was something to do."""
        for ch in map(self.channel, c["channels"]):
            if not (self.due(ch, c) or c["daily"] and not ch["listed"] and not ch["error"]): continue
            if ch["listed"]: self.look(ch["name"])
            else: self.list_page(ch)
            return True
        return False

    def search(self):
        """The person asks for it: lists every channel, or looks for new videos."""
        if self.held(): raise dk.DeckError("The work is paused or stopped. Go on with it first")
        self.asked = set(self.config()["channels"])
        self.resume()

    def next_listed(self, c):
        """The next video to fetch: the person's own first, then from the channel that got the fewest so far. There sure games go first, then the oldest."""
        usable = [n for n in SERVICES if self.usable(n)]
        rows = self.db.all("SELECT * FROM videos WHERE status='listed'" + ("" if c["daily"] else " AND (manual=1 OR by_hand=1)"))
        rows = [r for r in rows if not usable or set(usable) - set((r["empty"] or "").split()) or (self.texts / f"{r['id']}.txt").exists()]
        own = [r for r in rows if r["manual"] or r["by_hand"]]
        if own: return min(own, key=lambda r: (r["id"] in self.refused, -r["manual"], r["added"]))
        ready = [x["name"] for x in self.db.all("SELECT name FROM channels WHERE listed=1") if x["name"] in c["channels"]]
        got = {n: self.db.one("SELECT COUNT(*) n FROM videos WHERE source=? AND status NOT IN ('listed','aside')", n)["n"] for n in ready}
        return min((r for r in rows if r["source"] in got), key=lambda r: (r["id"] in self.refused, got[r["source"]], ready.index(r["source"]), not has_word(SERIES, r["title"]), r["place"]), default=None)

    def pick(self, vid, wanted):
        """The person moves a video of a channel to the games, or away from them."""
        self.db.run("UPDATE videos SET status=?, by_hand=1 WHERE id=? AND status IN ('listed','aside','waiting')", "listed" if wanted else "aside", vid)
        self.nudge()

    def left_out(self, channel):
        """What the title rules, the length, the person or the AI left out."""
        return self.db.all("SELECT id, title, seconds, status, url, note FROM videos WHERE source=? AND status IN ('aside','skipped') ORDER BY status DESC, place", channel)

    def games(self, channel):
        """The videos of a channel that aren't left out, or the ones without a channel of the settings, and how far each one is.

        `done` counts the finished steps: transcript, synthesized, judged. Then `passed` says how it ended.
        """
        names = self.config()["channels"]
        where, args = ("v.source=? AND v.status!='skipped'", [channel]) if channel else (f"(v.source IS NULL OR v.source NOT IN ({','.join('?' * len(names))}))", names)
        rows = self.db.all(f"""SELECT v.id, v.title, v.channel, v.published, v.url, v.status, v.note, v.uploaded, v.again, {VERDICT} passed, COALESCE(j.score, v.score) score
            FROM {JUDGED} WHERE {where} AND v.status NOT IN ('aside','removed')
            ORDER BY CASE v.status WHEN 'working' THEN 0 WHEN 'review' THEN 1 WHEN 'failed' THEN 2 WHEN 'verified' THEN 3 WHEN 'skipped' THEN 4 WHEN 'waiting' THEN 5 ELSE 6 END,
            {VERDICT}, CASE WHEN v.status IN ('waiting','listed') THEN COALESCE(v.place, v.added) ELSE -v.added END""", *args)
        at = {w["id"]: w for w in self.at_work()}
        texts, drafts = ({f.stem for f in folder.iterdir()} for folder in (self.texts, self.drafts))
        for r in rows:
            r["done"] = 3 if r["passed"] is not None else (r["id"] in texts) + (r["id"] in texts and r["id"] in drafts)
            r["uploaded"] = bool(r["uploaded"])
            if now := at.get(r["id"]): r.update(status="working", passed=None, stage=now["stage"], minutes=now["minutes"])
            if r["status"] == "listed" and (self.fetching or [None])[0] == r["id"]: r["status"] = "fetching"
        return rows

    def upload(self, body):
        if body.file:
            try:
                text = read_upload(body.filename, base64.b64decode(body.file, validate=True))
            except binascii.Error as e:
                raise dk.DeckError("The file did not arrive in one piece") from e
        else:
            text = body.text.strip()
        hit = VIDEO.search(body.link.strip()) if body.link.strip() else None
        if body.link.strip() and not hit: raise dk.DeckError("That is not a YouTube video link")
        if not text and not hit: raise dk.DeckError("Add a transcript, or a YouTube link to fetch it from")
        if text and len(text) < 500: raise dk.DeckError("That is too short to be the transcript of a game")
        if not text and not self.has_service(): raise dk.DeckError("Fetching a transcript needs a transcript service key. Set it in Portainer, or paste the transcript")
        vid = hit[1] if hit else "upload-" + hashlib.sha256(text.encode()).hexdigest()[:10]
        old = self.db.one("SELECT status, manual FROM videos WHERE id=?", vid)
        if old and old["status"] in ("waiting", "working") or old and old["status"] == "listed" and old["manual"]: raise dk.DeckError("That game is already in the queue")
        if old: self.delete(vid, forget=True)
        if text: (self.texts / f"{vid}.txt").write_text(text, encoding="utf-8")
        self.add({"id": vid, "title": body.title.strip() or Path(body.filename).stem, "description": body.decks, "url": watch(vid) if hit else None},
                 "listed" if hit else "waiting", manual=1)
        self.resume()
        return vid

    # ----- one video

    def fetch(self, video):
        """Gets what the AI needs, and never pays for the same thing twice. Returns (status, note)."""
        local = self.texts / f"{video['id']}.txt"
        if not local.exists():
            if not any(self.usable(n) for n in SERVICES): self.ask("transcript", video["id"])      # says why
            got = self.ask_transcript(video)
            if not got and self.agreed(video["id"]): return "skipped", "No transcript"
            if not got:
                if not any(self.usable(n) for n in SERVICES): self.ask("transcript", video["id"])
                return "listed", "No transcript yet, another service has to try"
            part = local.with_suffix(".part")
            part.write_text(got["text"], encoding="utf-8")
            part.replace(local)
            self.learn(video, got)
        if not video["manual"] and not looks_like_game(local.read_text(encoding="utf-8"), video["title"]): return "skipped", "Not a Commander game"
        if not video["description"] and not video["detailed"]:      # the decklists are linked there
            try:
                self.learn(video, self.ask("details", video["id"]))
                self.db.run("UPDATE videos SET detailed=1 WHERE id=?", video["id"])
            except Blocked as e:
                log.warning("no description for %s: %s", video["id"], e)
        return "waiting", None

    def say(self, vid, stage):
        """What is being done with a game, for the page."""
        if vid in self.work: self.work[vid]["stage"] = stage

    def at_work(self):
        titles = {r["id"]: r["title"] for r in self.db.all(f"SELECT id, title FROM videos WHERE id IN ({','.join('?' * len(self.work))})", *self.work)} if self.work else {}
        return [{"id": vid, "title": titles.get(vid) or vid, "kind": w["kind"], "stage": w["stage"], "minutes": int((time.time() - w["began"]) / 60),
                 "model": self.llm.using.get(w["thread"])} for vid, w in sorted(self.work.copy().items(), key=lambda x: x[1]["began"])]

    def ask_ai(self, kind, prompt, schema, prefer=None):
        """One request. An answer shows that a model works again, so a pause that another game has caused ends."""
        began = time.time()
        try: answer = self.llm.ask({"read": "videos"}.get(kind, kind), prompt, schema, prefer=prefer)
        except Blocked as e:
            e.began = began
            raise
        self.slow.pop(kind, None)
        with self.taking: self.db.set_setting("videos_shares", {**self.shares(), kind: self.shares()[kind] + 1})
        blocked, until, renews = BLOCKS[kind]
        if self.state[blocked]:
            self.state.update({blocked: None, until: 0, renews: None})
            self.nudge()
        return answer

    def read(self, video):
        """Has the AI write down the game. Everything after that is checked without an AI. Returns (status, note)."""
        text = (self.texts / f"{video['id']}.txt").read_text(encoding="utf-8")
        with self.checking: decks = linked_decks(video["description"])
        prompt = self.prompts.active("synthesis")
        answer = self.ask_ai("read", fill(self.prompts.text("synthesis", prompt), material(video, text, decks)), SCHEMA)
        if not answer.data["is_commander_game"]:
            note = "Not a Commander game" + (f": {answer.data['why']}" if answer.data["why"] else "") + f" (read by {answer.model})"
            if video["manual"] or video["by_hand"] or video["refuted"]: return "skipped", note
            self.db.run("UPDATE videos SET refuted=? WHERE id=?", renewal(), video["id"])      # its title and its words speak for a game, and a weak model may have stood in
            return "waiting", self.doubted(note)
        self.save_draft(self.drafts / f"{video['id']}.json", {"game": answer.data, "model": answer.model, "prompts": {"synthesis": prompt}})
        return "waiting", None

    def check(self, video):
        """The judge and Forge say whether the game is correct. No AI. Returns (status, note)."""
        c, vid = self.config(), video["id"]
        state = json.loads((self.drafts / f"{vid}.json").read_text(encoding="utf-8"))
        old = state.get("old")      # what is known about a game that is only checked again
        with self.checking: decks = linked_decks(video["description"])
        try: now = self.weigh(video, state["game"], decks, c)
        except dk.DeckError as e: raise Later(f"The cards could not be looked up: {e}", time.time() + 600) from e
        if now[0][0] == 0: now = self.with_forge(vid, now)      # what the judge refuses needs no second opinion
        made = state["model"] + (f", corrected by {state['helper']}" if state.get("helper") else "")
        now.record["made"] = old["made"] if old else f"{date.today()} with {made}"
        if state.get("prompts"): now.record["prompts"] = state["prompts"]
        if old: now.record["check"].update(old["check"])
        good = self.keep_game(vid, now.record, now.score, now.tried)
        if not old and state.get("prompts"): self.prompts.result(vid, "synthesis", state["prompts"], state["model"], state["game"], good and (now.score or 0) < 2)
        (self.drafts / f"{vid}.json").unlink(missing_ok=True)
        if good: (self.halves / f"{vid}.json").unlink(missing_ok=True)
        if old and not good: return "review", old["note"]
        return "verified" if good else "review", "; ".join([*now.record["check"]["problems"], *(f"the judge found a big error: {x}" for x in now.big), *said_by_forge(now.record), f"read by {made}"])

    def keep_game(self, vid, record, score, tried=None):
        """Stores a finished game, with what Forge made of it. Returns whether it passed the checks."""
        good = record["check"]["status"] == "verified"
        self.write((self.matches if good else self.review) / f"{vid}.json", record)
        (self.review if good else self.matches).joinpath(f"{vid}.json").unlink(missing_ok=True)
        self.db.run("UPDATE videos SET score=? WHERE id=?", score, vid)
        self.db.run("DELETE FROM judgements WHERE match_id=?", f"video:{vid}")      # of an earlier reading; the judge does this one again
        if good and tried: self.rebuilder.adopt(self.matches / f"{vid}.json", tried)
        return good

    # ----- a game that did not pass

    def postpone(self, kind, video, e):
        """This game waits, and the others go on. When the AI was too slow three times in a row, it isn't the game, so all of them wait.
        Requests that were on their way together count once. Returns whether to go on."""
        self.later[video["id"]] = e.until or time.time() + 3600
        if isinstance(e, Broken):      # longer each time, or a game whose answers always break would use up the requests
            n = self.breaks[video["id"]] = self.breaks.get(video["id"], 0) + 1
            self.later[video["id"]] = time.time() + min(600 * 3 ** (n - 1), 86400)
        if not isinstance(e, Slow): return True
        with self.taking:
            n, since = self.slow.get(kind, (0, 0))
            if getattr(e, "began", time.time()) >= since: n, since = n + 1, time.time()
            self.slow[kind] = (n, since)
        if n < 3: return True
        blocked, until, renews = BLOCKS[kind]
        self.state.update({renews: None, blocked: f"{e}, {n} times in a row", until: time.time() + min(1800 * 2 ** (n - 3), 4 * 3600)})
        return False

    def block(self, kind, e):
        blocked, until, renews = BLOCKS[kind]
        self.state.update({blocked: str(e), until: e.until or time.time() + 3600, renews: getattr(e, "renews", None)})
        if getattr(e, "daily", False): self.db.set_setting("videos_scarce", time.time())

    def rests(self, kind):
        """Whether this stage waits. When its time is over, one game tries, and the others wait until a model has answered it."""
        blocked, until, _ = BLOCKS[kind]
        return bool(self.state[blocked]) and (time.time() < self.state[until] or any(w["kind"] == kind for w in self.work.copy().values()))

    def take(self, kind, choose, stage):
        """The next game for this thread, which no other thread gets, or None."""
        with self.taking:
            video = choose()
            if video: self.work[video["id"]] = {"kind": kind, "stage": stage, "began": time.time(), "thread": threading.get_ident()}
            return video

    def count(self, what, n):
        """Counts a game of today. It counts from the moment it is taken, so that several threads can't pass the number per day together."""
        with self.taking:
            day, count = self.db.get_setting(what, ["", 0])
            self.db.set_setting(what, [str(date.today()), max(0, (count if day == str(date.today()) else 0) + n)])

    def rebuilt_today(self):
        day, count = self.db.get_setting("videos_rebuilt", ["", 0])
        return count if day == str(date.today()) else 0

    def failed(self):
        """The games that did not pass and were not read again yet. `counts` when it would be one of the number per day: neither asked for by the person nor begun."""
        begun = {f.stem for f in self.halves.glob("*.json")}
        rows = [r for r in self.db.all(f"""SELECT v.*, {VERDICT} passed FROM {JUDGED} WHERE v.status IN ('review','failed','verified') AND COALESCE(v.again,'')!='done'""")
                if r["id"] not in self.work and (r["again"] or r["status"] == "failed" or r["passed"] == 0) and (self.texts / f"{r['id']}.txt").exists()]
        rows = [{**r, "counts": not r["again"] and r["id"] not in begun} for r in rows]
        return [r for r in rows if not r["counts"] or not (self.rebuilder and self.rebuilder.matches.noted(f"video:{r['id']}"))]

    def next_failed(self, c):
        """The next game to read again: the ones the person asked for, then the ones that were begun, then the others up to the number per day."""
        free = self.rebuilt_today() < c["rebuilds"]
        rows = [r for r in self.failed() if time.time() >= self.later.get(r["id"], 0) and (free or not r["counts"])]
        return min(rows, key=lambda r: (not r["again"], r["counts"], r["added"]), default=None)

    def shares(self):
        """How many requests were answered for first readings and for rebuilding, on Google's day."""
        day = int(renewal())
        now = self.db.get_setting("videos_shares", {})
        return now if now.get("day") == day else {"day": day, "read": 0, "rebuild": 0}

    def first(self, c):
        """How many readings go before the next rebuild. While requests are scarce and transcripts wait, rebuilding gets a quarter of them, one game at a time:
        a first reading is one request, a rebuild is several, but the games that failed must not wait forever."""
        if not self.scarce() or not self.readable(c): return 0
        now = self.shares()
        return max(0, READINGS * now["rebuild"] - now["read"] + 1)

    def why_waiting(self, c):
        """How many failed games wait to be rebuilt, and what for."""
        rows = self.failed()
        if not rows: return None
        soon = [r for r in rows if time.time() >= self.later.get(r["id"], 0)]
        out = {"games": len(rows)}
        if not soon: return {**out, "why": "later", "until": min(self.later[r["id"]] for r in rows)}
        if any(not r["counts"] for r in soon): return {**out, "why": "next"}
        if self.rebuilt_today() >= c["rebuilds"]: return {**out, "why": "number" if c["rebuilds"] else "off"}
        n = self.first(c)
        return {**out, "why": "readings", "readings": n} if n else {**out, "why": "next"}

    def scarce(self):
        """Whether a model was at its limit per day not long ago, so that every request counts."""
        return time.time() < self.db.get_setting("videos_scarce", 0) + SCARCE

    def rebuild_next(self, c):
        def choose():
            if self.rests("rebuild"): return None
            video = self.next_failed(c)
            if video and video["counts"] and (self.first(c) or self.scarce() and self.readable(c) and any(w["kind"] == "rebuild" for w in self.work.copy().values())): return None
            if video and video["counts"]: self.count("videos_rebuilt", 1)
            return video
        video = self.take("rebuild", choose, "Reading it again in parts")
        if not video: return False
        vid = video["id"]
        half, used = self.halves / f"{vid}.json", False
        try:
            try:
                status, note = self.rebuild(video, c)
            except Later as e: return self.postpone("rebuild", video, e)
            except Blocked as e:      # a limit, or a model that has to come back. What is done so far is kept
                self.block("rebuild", e)
                return False
            except Stopped: return False
            except dk.DeckError as e: return self.postpone("rebuild", video, Later(str(e), time.time() + 600))      # the card service is away
            except Problem as e: status, note = video["status"], self.tried(video, str(e))
            except Exception as e:
                log.exception("rebuilding %s failed", vid)
                status, note = video["status"], self.tried(video, f"something went wrong: {e}")
            self.db.run("UPDATE videos SET status=?, note=?, again='done' WHERE id=?", status, note, vid)
            used = half.exists()
            for folder in (self.halves, self.drafts): (folder / f"{vid}.json").unlink(missing_ok=True)
            return True
        finally:
            if video["counts"] and not used and not half.exists(): self.count("videos_rebuilt", -1)      # no model answered, or none was needed
            self.work.pop(vid)

    @staticmethod
    def tried(video, why):
        return "; ".join(filter(None, [video["note"], f"reading it again in parts did not help: {why}"]))

    def rebuild(self, video, c):
        """Reads the transcript again in parts, has the judge and Forge look at the result, and keeps the better game. Returns (status, note)."""
        vid, half, know = video["id"], self.halves / f"{video['id']}.json", self.db.card
        text = (self.texts / f"{vid}.txt").read_text(encoding="utf-8")
        with self.checking: decks = linked_decks(video["description"])
        stored = next((p for p in (self.matches / f"{vid}.json", self.review / f"{vid}.json") if p.exists()), None)
        old = json.loads(stored.read_text(encoding="utf-8")) if stored else None
        first = self.as_game(old) if old else None
        before = self.weigh(video, first, decks, c) if first else None
        said = old and old["check"].get("forge") or {}
        if before and said.get("problem"):      # Forge played this very game before
            before.findings = before.findings + [{"play": None, "text": f"Forge's rules engine had trouble here: {n}", "worth": True, "key": f"forge {n}"} for n in said.get("notes", [])]
        if before: before = before.refused(said) if said.get("problem") else self.with_forge(vid, before) if before[0][0] == 0 else before
        if before and before[0][0] == 0 and not video["again"]:      # the checks know more by now, and it passes without the AI
            record = {**before.record, "made": old["made"], **({"prompts": old["prompts"]} if old.get("prompts") else {})}
            for k in ("judge", "rebuilt"):
                if k in old["check"]: record["check"][k] = old["check"][k]
            self.keep_game(vid, record, before.score, before.tried)
            self.db.run("UPDATE videos SET uploaded=0 WHERE id=?", vid)
            return "verified", f"passes since the checks were improved; {old['made'].partition(' with ')[2] and 'read by ' + old['made'].partition(' with ')[2]}"
        if first and not first["plays"]: first = {**first, "winner": "", "eliminated": []}
        state = json.loads(half.read_text(encoding="utf-8")) if half.exists() else {"at": 0, "game": reconstruct.begin(first), "models": [], "rounds": 0, "told": [], "out": 0, "split": [reconstruct.SIZE, reconstruct.MOST],
                                                                                          "fix": bool(before and before[0][0] and "rebuilt" not in old["check"] and reconstruct.nearly(before.record["check"]["problems"]))}

        # A rebuild keeps the versions it began with, also when it goes on days later. The ones from before there were versions began with v1.
        versions = state.setdefault("prompts", {k: "v1" if half.exists() else self.prompts.active(k) for k in ("reconstruction", "correction")})
        read, mend = (self.prompts.text(k, versions[k]) for k in ("reconstruction", "correction"))

        def ask(prompt, schema):
            if self.held() == "stopped": raise Stopped
            answer = self.ask_ai("rebuild", prompt, schema, prefer=state["models"][0] if state["models"] else None)
            if answer.model not in state["models"]: state["models"].append(answer.model)
            return answer.data

        def weigh(x):
            self.say(vid, "Checking it, with the judge and Forge")
            return self.with_forge(vid, self.weigh(video, x, decks, c))

        def correct(now, game, name):
            """The AI goes through what the judge and Forge found, until the game passes or nothing new comes up. `name` is where the state keeps the game."""
            while state["rounds"] < reconstruct.ROUNDS and now[0][0]:
                new = [f for f in now.findings if f["key"] not in state["told"]]
                if not any(f["worth"] for f in new): break
                self.say(vid, f"Correcting what the judge and Forge found, round {state['rounds'] + 1}")
                answer = ask(corrections.request(mend, facts, game, new[:60]), corrections.schema(SCHEMA, deduce=True))
                better, used = corrections.apply(game, answer, corrections.Transcript(text), deduce=reconstruct.known_cards(game))
                state.update(rounds=state["rounds"] + 1, told=[*state["told"], *(f["key"] for f in new)])
                if used:
                    after = weigh(better)
                    if after[0] <= now[0]:
                        now, game = after, better
                        state["corrected"] = True
                    else: used = 0
                state[name] = game
                self.save_draft(half, state)
                if not used: break
            return now, game

        facts = material(video, text, decks)
        mended = weigh(state["mended"]) if state.get("mended") else None
        if state.get("fix"):      # a game that nearly passes: one or two requests about what was found may be enough
            now, game = correct(mended or before, state.get("mended") or first, "mended")
            if not now[0][0]:
                self.prompts.result(vid, "correction", self.took_part(state, 0), " and ".join(state["models"]), game, True)
                return self.keep_rebuilt_game(video, now, game, state, 0, first_by=old["made"].partition(" with ")[2], first_prompts=old.get("prompts"))
            if state.get("mended"):
                mended = now
                state.update(rounds=0, told=[], game=reconstruct.begin(game))
            state["fix"] = False
            if mended: self.save_draft(half, state)
        if mended: first = state["mended"]
        game, pieces = state["game"], reconstruct.split(text, *state.get("split", reconstruct.FORMER))
        known = mended or before
        wrong = [f["text"] for f in known.findings] + (known.record["check"].get("forge") or {}).get("notes", []) if known else []
        for i, (lead, part) in enumerate(pieces):
            if i < state["at"]: continue
            self.say(vid, f"Reading it again, part {i + 1} of {len(pieces)}")
            answer = state.get("thin") or ask(reconstruct.request(read, facts, game, first, lead, part, know, wrong), reconstruct.schema(SCHEMA))
            n = reconstruct.few(answer, part)
            if n is not None:
                state["thin"] = answer      # it cost a request, so it is kept in case the next one has to wait
                self.save_draft(half, state)
                more = ask(reconstruct.request(read, facts, game, first, lead, part, know, wrong, few=n), reconstruct.schema(SCHEMA))
                if len(more["plays"]) > n: answer = more
            state.pop("thin", None)
            state["out"] += answer["game"] == "none"
            reconstruct.join(game, answer, corrections.Transcript(lead + part))
            if game["plays"]: self.weigh(video, game, decks, c)      # tidies the names of the cards, and looks them up
            state["at"] = len(pieces) if answer["game"] == "over" and game["plays"] else i + 1
            self.save_draft(half, state)
        if not game["plays"]:
            if state["out"] == len(pieces) and not first: return "skipped", "Not a Commander game"
            raise Problem("no plays were found")

        now, game = correct(weigh(game), game, "game")
        parts = len(pieces)
        self.prompts.result(vid, "reconstruction", self.took_part(state, parts), " and ".join(state["models"]), game, not now[0][0])
        if mended and now[0] >= mended[0]: now, game, parts = mended, state["mended"], 0      # the corrected first reading was as good
        if before and (now[0] >= before[0] or video["status"] == "verified" and now.record["check"]["status"] != "verified"):
            return video["status"], self.tried(video, "; ".join(now.record["check"]["problems"]) or "the first reading was as good")
        return self.keep_rebuilt_game(video, now, game, state, parts, first_by=old["made"].partition(" with ")[2] if old else "", first_prompts=old and old.get("prompts"))

    @staticmethod
    def took_part(state, parts):
        """The versions of the prompts that a rebuilt game comes from."""
        return {k: state["prompts"][k] for k, was_used in (("reconstruction", parts), ("correction", state.get("corrected"))) if was_used}

    def keep_rebuilt_game(self, video, now, game, state, parts, first_by, first_prompts):
        """Stores what came of it. Without parts it is the first reading with corrections. Returns (status, note)."""
        vid, made, record, heard = video["id"], " and ".join(state["models"]), now.record, reconstruct.told(game)
        if not parts: made = f"{first_by}, corrected by {made}"
        record["made"] = f"{date.today()} with {made}"
        record["check"]["rebuilt"] = {**heard, "parts": parts, "rounds": state["rounds"]}
        record["prompts"] = {**(first_prompts or {}), **self.took_part(state, parts)}
        good = self.keep_game(vid, record, now.score, now.tried)
        self.db.run("UPDATE videos SET uploaded=0 WHERE id=?", vid)
        counts = (f"rebuilt from {parts} {'part' if parts == 1 else 'parts'} of the transcript" if parts else "corrected where the checks found something") + f": {heard['heard']} plays heard"
        for k, words in (("unproven", "without proof"), ("deduced", "worked out from other plays")):
            if heard[k]: counts += f", {heard[k]} {words}"
        return "verified" if good else "review", "; ".join([*record["check"]["problems"], *(f"the judge found a big error: {x}" for x in now.big), *said_by_forge(record), counts, f"read by {made}"])

    def weigh(self, video, game, decks, c):
        """What the judge and the other rules without Forge say about a game."""
        with self.checking: record, findings, wrong, score, big = self.examine(video, game, decks, c)
        extra = reconstruct.doubts(game) if any(p.get("basis") for p in game["plays"]) else []
        if extra:
            record["check"]["problems"] += extra
            record["check"]["status"] = "needs review"
        return Verdict(record, findings, wrong, score, big)

    def with_forge(self, vid, verdict):
        """The same after Forge has played the game. When Forge can't, for whatever reason, that says nothing about the game."""
        tried = self.rebuilder and self.rebuilder.trial(vid, verdict.record)
        try:
            if tried and tried[0]["report"]["status"] == "timeout": tried = None      # it saw only the first part
            if tried: found, said = reconstruct.forge_findings(tried[0], verdict.record), reconstruct.forge_verdict(tried[0], verdict.record)
        except Exception:
            log.exception("what Forge said about %s can't be read", vid)
            tried = None
        if not tried: return verdict.refused({"checked": False})
        verdict.tried = tried
        plays = verdict.record["plays"]
        for f in found: f["key"] = f"forge {plays[f['play']]['turn']} {plays[f['play']]['text']}"
        verdict.findings = verdict.findings + found
        return verdict.refused(said)

    @staticmethod
    def save_draft(path, state):
        part = path.with_suffix(".part")
        part.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        part.replace(path)

    def examine(self, video, game, decks, c):
        """(the record, what the judge would ask about, how much is surely wrong, its score, the big errors behind it)"""
        check, by_seat = verify(game, decks, c["min_plays"], c["min_ok"] / 100)
        record = {"id": ("youtube-" if video["url"] else "") + video["id"], "tags": tags(video, game, by_seat), "check": check,
                  "winner": game["winner"] or None, "turns": game["turns"], "eliminated": game["eliminated"], "made": "", "plays": game["plays"]}
        names = judge.card_names(record)
        missing = [n for n in names if not self.db.card(n)]
        try:
            if missing: self.db.save_cards(dk.lookup_cards(missing))
        except dk.DeckError as e:
            log.warning("judging with the cards the app knows: %s", e)
        verdict = judge.judge_video(record, self.db.card)
        errors = verdict["errors"]
        bad = [(k, x) for k, p in enumerate(record["plays"]) for x in p.get("issues") or []]
        found = [{"play": k, "text": f"{x}.", "worth": record["plays"][k]["action"] in ("land", "cast")} for k, x in bad] + [{"play": e["play"], "text": f"{e['title']}. {e['why']}"} for e in errors]
        found += [{"play": None, "text": f"{x}."} for x in check["problems"] if "of the plays pass" not in x] 
        holes = judge.gaps(record, self.db.card, {x["name"] for d in decks for x in d["cards"]})
        record["check"]["gaps"] = [h["text"] for h in holes]
        found += holes
        for f in found:      # play numbers move when plays are added
            p = record["plays"][f["play"]] if f["play"] is not None else {}
            f.setdefault("worth", True)
            f["key"] = f"{p.get('turn')} {p.get('seat')} {f['text']}"
        big = list(dict.fromkeys(e["title"] for e in errors if e["sure"] and e["severity"] == 2))
        return record, found, len(bad) + sum(e["sure"] for e in errors) + len(check["problems"]), verdict["score"], big

    @staticmethod
    def write(path, record):
        """One play per line, so changes read well on GitHub. Renamed into place, so nobody reads half a file."""
        head = json.dumps({k: v for k, v in record.items() if k != "plays"}, ensure_ascii=False, indent=1)
        rows = ",\n".join("  " + json.dumps(p, ensure_ascii=False) for p in record["plays"])
        part = path.with_suffix(".part")
        part.write_text(f'{head[:-2]},\n "plays": [\n{rows}\n ]\n}}\n', encoding="utf-8")
        part.replace(path)

    def accept(self, vid):
        """The person looked at a doubtful game and wants it anyway."""
        path = self.review / f"{vid}.json"
        if not path.exists(): raise dk.DeckError("That game is not waiting for a decision")
        record = json.loads(path.read_text(encoding="utf-8"))
        record["check"]["status"] = "accepted by hand"
        self.write(self.matches / f"{vid}.json", record)
        path.unlink()
        (self.halves / f"{vid}.json").unlink(missing_ok=True)
        self.db.run("UPDATE videos SET again='done' WHERE id=?", vid)
        self.db.run("UPDATE videos SET status='verified', note=? || COALESCE(': ' || note, '') WHERE id=?", ACCEPTED, vid)
        self.nudge()

    def again(self, vid):
        """The person wants this game to be read again in parts now."""
        if not (self.texts / f"{vid}.txt").exists(): raise dk.DeckError("The app has no transcript of this video")
        if not self.db.one("SELECT 1 FROM videos WHERE id=? AND status IN ('review','failed','verified')", vid): raise dk.DeckError("This one has to be read a first time before")
        self.db.run("UPDATE videos SET again='asked' WHERE id=?", vid)
        self.resume()

    def retry(self, vid):
        if vid in self.work: raise dk.DeckError("The app is working on this game now. Try again when it is done")
        for folder in (self.matches, self.review, self.drafts, self.halves):
            (folder / f"{vid}.json").unlink(missing_ok=True)
        status = "waiting" if (self.texts / f"{vid}.txt").exists() else "listed"
        self.db.run("UPDATE videos SET status=?, note=NULL, uploaded=0, by_hand=1, again=NULL, refuted=NULL WHERE id=? AND status!='working'", status, vid)
        self.resume()

    def nearly_empty(self):
        """The doubtful games of which the AI wrote down next to nothing. That says more about the model than about the video.
        A game that is half rebuilt is left alone, because its parts have already cost requests."""
        most = self.config()["min_plays"] / 2
        rows = self.db.all("SELECT id, note FROM videos WHERE status='review' AND note LIKE 'only %'")
        return [r["id"] for r in rows if (n := re.match(r"only (\d+) plays", r["note"])) and int(n[1]) < most and r["id"] not in self.work
                and not (self.halves / f"{r['id']}.json").exists() and (self.texts / f"{r['id']}.txt").exists()]

    def read_empty(self):
        """Puts them back in the queue, for instance after another model was chosen. Their transcripts are here. The person asked
        for it, so the number per day doesn't hold, as when they press it for one game."""
        for vid in self.nearly_empty():
            for folder in (self.review, self.drafts): (folder / f"{vid}.json").unlink(missing_ok=True)
            self.db.run("UPDATE videos SET status='waiting', note=NULL, again=NULL, by_hand=1 WHERE id=? AND status='review'", vid)
        self.resume()

    def delete(self, vid, forget=False):
        """A video from a channel is only hidden, or the next search would bring it back."""
        for path in (self.matches / f"{vid}.json", self.review / f"{vid}.json", self.texts / f"{vid}.txt", self.drafts / f"{vid}.json", self.halves / f"{vid}.json"):
            path.unlink(missing_ok=True)
        self.db.run("DELETE FROM videos WHERE id=? AND (manual=1 OR ?)", vid, int(forget))
        self.db.run("UPDATE videos SET status='removed' WHERE id=?", vid)

    # ----- GitHub

    def push(self, vid):
        c = self.config()
        url = f"{GITHUB}/repos/{c['github_repo']}/contents/{FOLDER}/{vid}.json"
        headers = {"Authorization": f"Bearer {self.secret('github_token')}", "Accept": "application/vnd.github+json"}
        try:
            old = httpx.get(url, params={"ref": c["github_branch"]}, headers=headers, timeout=30)
            body = {"message": f"Add the Commander game {vid}\n\n[skip ci]", "branch": c["github_branch"],
                    "content": base64.b64encode((self.matches / f"{vid}.json").read_bytes()).decode()}
            if old.status_code == 200: body["sha"] = old.json()["sha"]
            r = old if old.status_code == 401 else httpx.put(url, json=body, headers=headers, timeout=60)
        except httpx.HTTPError as e:
            raise Problem(f"Could not reach GitHub: {e}") from e
        if r.status_code not in (200, 201):
            raise Problem({401: "GitHub does not accept GITHUB_TOKEN",
                           403: "The GitHub token may not write to this repository. It needs Contents: read and write",
                           404: "GitHub cannot find that repository or branch, or the token has no access to it"}.get(
                               r.status_code, f"GitHub answered with error {r.status_code}"))

    def upload_finished(self):
        if not self.config()["github_upload"] or not self.secret("github_token") or time.time() < self.state["upload_after"]: return
        for v in self.db.all("SELECT id FROM videos WHERE status='verified' AND uploaded=0 ORDER BY added"):
            try:
                self.push(v["id"])
            except Problem as e:
                self.state.update(upload_error=str(e), upload_after=time.time() + 3600)
                return
            self.db.run("UPDATE videos SET uploaded=1 WHERE id=?", v["id"])
            self.state["upload_error"] = None

    def look_for_prompts(self, force=False):
        """New versions of the prompts are in the repository, which the token for the uploads can read."""
        c = self.config()
        self.prompts.look(GITHUB, c["github_repo"], c["github_branch"], self.secret("github_token"), force)

    # ----- the worker

    def start(self):
        self.closing = False
        for kind in self.wakes:
            self.threads[kind] = threading.Thread(target=self._loop, args=(kind,), daemon=True)
            self.threads[kind].start()

    def close(self):
        """The app is being updated: a transcript that is on its way is paid for, so it is waited for. The AI's answer would take too long."""
        self.closing = True
        self.nudge()
        if "fetch" in self.threads: self.threads["fetch"].join(100)

    def nudge(self):
        for w in self.wakes.values(): w.set()

    def _loop(self, name):
        kind, _, number = name.partition(" ")
        while not self.closing:
            try:
                busy = not (number and int(number) > self.config()["parallel"]) and self.step(kind)
            except Exception:
                log.exception("video step failed")
                busy = False
            if not busy and not self.closing:
                self.wakes[name].wait(30)
                self.wakes[name].clear()

    def step(self, kind=None):
        """Does one piece of work, of this kind or of each. Returns whether there may be more."""
        c, busy = self.config(), False
        if kind in (None, "fetch"):
            self.settle()
            self.upload_finished()
            self.look_for_prompts()
            busy = not self.held() and self.fetch_next(c)
            self.count_credits()
        for this, work in (("rebuild", self.rebuild_next), ("check", self.check_next), ("read", self.read_next)):
            if kind in (None, this) and self.held() != "stopped": busy = work(c) or busy
        if busy: self.nudge()       # what one did may be work for the other
        return busy

    def fetch_next(self, c):
        if time.time() < self.state["fetch_until"]: return False
        busy, stuck = False, None
        try:
            try: busy = self.list_channels(c)
            except Blocked as e: stuck = e      # a transcript may still be possible
            if self.held() or self.closing: return False
            video = self.next_listed(c)
            if video:
                self.fetching = (video["id"], video["title"] or video["id"])
                try: status, note = self.fetch(video)
                except Blocked: raise
                except Exception as e:
                    log.exception("fetching %s failed", video["id"])
                    status, note = "failed", f"Something went wrong: {e}"
                self.db.run("UPDATE videos SET status=?, note=?, added=? WHERE id=? AND status='listed'", status, note, time.time(), video["id"])
            if stuck and not video: raise stuck
            if not video and not busy and c["daily"] and self.db.one("SELECT 1 FROM videos WHERE status='listed' AND empty!=''") and self.resting:
                raise Blocked("The videos that are left need another service: " + ", ".join(self.spent()))
            if busy or video: self.state.update(fetch_blocked=None, fetch_until=0)
            return bool(busy or video)
        except Blocked as e:
            self.state.update(fetch_blocked=str(e), fetch_until=self.next_try())
        except Exception as e:
            log.exception("listing failed")
            self.state.update(fetch_blocked=f"Listing the channels failed: {e}", fetch_until=time.time() + 3600)
        finally: self.fetching = None
        return False

    def read_today(self):
        day, count = self.db.get_setting("videos_read", ["", 0])
        return count if day == str(date.today()) else 0

    def readable(self, c):
        """The transcripts that the AI may read now."""
        if self.rests("read"): return []
        drafts, free = {f.stem for f in self.drafts.glob("*.json")}, self.read_today() < c["limit"]
        return [r for r in self.db.all("SELECT * FROM videos WHERE status='waiting'")
                if r["id"] not in drafts and time.time() >= max(self.later.get(r["id"], 0), r["refuted"] or 0) and (r["manual"] or r["by_hand"] or free)]

    def read_next(self, c):
        """Has the AI read the next transcript. Its answer is a draft, which check_next() takes."""
        def choose():
            video = min(self.readable(c), key=lambda r: (-r["manual"], -r["by_hand"], bool(r["refuted"]) and not has_word(SERIES, r["title"]), not has_word(SERIES, r["title"]), r["added"]), default=None)
            if not video: return None
            self.db.run("UPDATE videos SET status='working', note=NULL WHERE id=?", video["id"])
            video["counts"] = not video["manual"] and not video["by_hand"]
            if video["counts"]: self.count("videos_read", 1)
            return video
        return self.do("read", self.take("read", choose, "Reading"), self.read)

    def check_next(self, c):
        """Checks the next game that the AI has written down."""
        def choose():
            drafts = {f.stem for f in self.drafts.glob("*.json")}
            video = min((r for r in self.db.all("SELECT * FROM videos WHERE status='waiting'") if r["id"] in drafts and time.time() >= self.later.get(r["id"], 0)), key=lambda r: (-r["manual"], r["added"]), default=None)
            if video: self.db.run("UPDATE videos SET status='working', note=NULL WHERE id=?", video["id"])
            return video
        return self.do("check", self.take("check", choose, "Checking it, with the judge and Forge"), self.check)

    def do(self, kind, video, work):
        """Does the work on a game that was taken, and stores how it ended. Returns whether there may be more."""
        if not video: return False
        status, note, more, answered = "waiting", None, True, False
        try:
            status, note = work(video)
            answered = True
        except Later as e:      # the others can still be read
            note, more = str(e), self.postpone(kind, video, e)
        except Blocked as e:
            self.block(kind, e)
            more = False
        except (Problem, dk.DeckError) as e:
            status, note = "failed", str(e)
        except Exception as e:
            log.exception("video %s failed", video["id"])
            status, note = "failed", f"Something went wrong: {e}"
        finally:
            with self.taking:
                if kind == "read" and video["counts"] and status == "waiting" and not answered and not (self.drafts / f"{video['id']}.json").exists(): self.count("videos_read", -1)      # it was not read
                self.db.run("UPDATE videos SET status=?, note=? WHERE id=?", status, note, video["id"])
                self.work.pop(video["id"])
        return more

    def progress(self, c):
        """How far each channel is."""
        out = []
        for name in c["channels"]:
            ch = self.db.one("SELECT * FROM channels WHERE name=?", name) or {"listed": 0, "error": None, "checked": 0}
            n = {r["status"]: r["n"] for r in self.db.all("SELECT status, COUNT(*) n FROM videos WHERE source=? GROUP BY status", name)}
            passed = self.db.one(f"SELECT COALESCE(SUM({VERDICT}), 0) n FROM {JUDGED} WHERE v.source=?", name)["n"]
            first = self.db.one("SELECT title FROM videos WHERE source=? AND status NOT IN ('aside','removed','skipped') ORDER BY place LIMIT 1", name)
            out.append({"name": name, "listed": bool(ch["listed"]), "error": ch["error"], "checked": ch["checked"] or None, "busy": name in self.asked,
                        "videos": sum(n.values()), "to_fetch": n.get("listed", 0), "likely": sum(n.values()) - n.get("aside", 0) - n.get("removed", 0), "to_read": n.get("waiting", 0) + n.get("working", 0),
                        "passed": passed, "not_passed": n.get("verified", 0) + n.get("review", 0) - passed, "failed": n.get("failed", 0), "skipped": n.get("skipped", 0),
                        "aside": n.get("aside", 0), "first": first and first["title"]})
        return out

    def view(self):
        c = self.config()
        return {**{k: self.state[k] for k in ("blocked", "fetch_blocked", "upload_error", "again_blocked")}, "searching": bool(self.asked), "services": self.services(),
                "until": self.state["until"] if self.state["blocked"] else None, "fetch_until": self.state["fetch_until"] if self.state["fetch_blocked"] else None,
                "hold": self.held(), "fetching": self.fetching and self.fetching[1], "daily_fixed": "daily" in self.given,
                "daily": c["daily"], "limit": c["limit"], "read_today": self.read_today(), "waiting_for_tomorrow": self.read_today() >= c["limit"], "channels": self.progress(c),
                "own": len(self.games("")), "rebuilds": c["rebuilds"], "nearly_empty": len(self.nearly_empty()), "rebuilt_today": self.rebuilt_today(), "again_until": self.state["again_until"] if self.state["again_blocked"] else None,
                "renews": self.state["renews"], "again_renews": self.state["again_renews"], "rebuild_waits": self.why_waiting(c), "requests": self.llm.tallied(), "work": self.at_work(), "parallel": c["parallel"]}


def routes(videos):
    router = APIRouter(prefix="/api/videos")

    def need(vid):
        row = videos.db.one("SELECT status FROM videos WHERE id=?", vid)
        if not row: raise HTTPException(404, "Not found")
        if row["status"] == "working" or vid in videos.work: raise dk.DeckError("This one is being read right now")

    @router.get("")
    def view():
        return videos.view()

    @router.get("/config")
    def config():
        return videos.public_config()

    @router.put("/config")
    def configure(body: Config):
        videos.configure(body)
        return videos.public_config()

    @router.post("/search", status_code=202)
    def search():
        if not videos.has_service(): raise dk.DeckError("Set the key of a transcript service in Portainer first")
        videos.search()
        return {"ok": True}

    @router.post("/nearly-empty", status_code=202)
    def read_empty():
        videos.read_empty()
        return {"ok": True}

    @router.put("/hold")
    def hold(body: Hold):
        videos.hold(body.state)
        return {"ok": True}

    @router.get("/left-out")
    def left_out(channel: str):
        return videos.left_out(channel)

    @router.get("/list")
    def games(channel: str = ""):
        return videos.games(channel)

    @router.get("/{vid}/transcript")
    def transcript(vid: str):
        path = videos.texts / f"{vid}.txt"
        if not videos.db.one("SELECT 1 FROM videos WHERE id=?", vid) or not path.exists(): raise HTTPException(404, "The app has no transcript of this video")
        return {"text": path.read_text(encoding="utf-8")}

    @router.post("", status_code=201)
    def upload(body: Upload):
        return {"id": videos.upload(body)}

    @router.post("/{vid}/{action}")
    def act(vid: str, action: str):
        need(vid)
        if action in ("pick", "leave"): videos.pick(vid, action == "pick")
        elif action in ("accept", "retry", "again"): getattr(videos, action)(vid)
        else: raise HTTPException(404, "Not found")
        return {"ok": True}

    @router.delete("/{vid}")
    def delete(vid: str):
        need(vid)
        videos.delete(vid)
        return {"ok": True}

    return router
