"""The person's own review of a match: a score and notes, kept in the training database next to the match."""
import json
import logging
import time
from collections import Counter
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .library import lines

log = logging.getLogger("reviews")

PLAYS = {"land": "land", "cast": "spell", "ability": "ability"}       # kinds of frames, and of options in a choice


class Score(BaseModel):
    score: Literal[0, 1, 2] | None


class Note(BaseModel):
    kind: Literal["bad", "illegal", "missed", "good", "other"]
    text: str = Field("", max_length=5000)
    better: str = Field("", max_length=5000)
    seat: int | None = Field(None, ge=0)
    step: int | None = Field(None, ge=0)


def learn(names, frame):
    """Adds the card names of a frame, by id. An ability goes by the name of its card."""
    names.update({k: c.get("name") for k, c in (frame.get("cards") or {}).items()})
    names.update({str(e["id"]): names.get(str(e["source"])) for e in (frame.get("zones") or {}).get("stack") or [] if e.get("source")})


def names_at(frames, step):
    names = {}
    for f in frames[:step + 1]:
        learn(names, f)
    return names


def happened(frame, names):
    """What a frame shows, comparable with a recorded choice: (seat, turn, kind, card). None when it is no choice."""
    kind, seat = frame.get("kind"), frame.get("seat")
    if seat is None or kind not in (*PLAYS, "attack", "block"):
        return None
    card = next((names[i] for i in map(str, frame.get("focus") or []) if names.get(i)), None) if kind in PLAYS else None
    return seat, frame.get("turn"), PLAYS.get(kind, kind), card


def chosen(choice, seats):
    """The same for a recorded choice. None for passes, and for attacks and blocks with nobody in them."""
    if choice["decision"] == "play":
        o = next((o for o in choice.get("options") or [] if o["id"] == choice["chosen"]), {})
        what = (o.get("kind"), o.get("card")) if o.get("kind") in PLAYS.values() else None
    else:
        what = (choice["decision"], None) if choice["decision"] in ("attack", "block") and choice.get("chosen") else None
    return what and (seats.get(choice["seat"]), choice["state"].get("turn"), *what)


def choice_of(frames, step, choices, seats):
    """The "n" of the choice that a frame shows. When a player did the same thing more than once in a turn, both lists must agree on
    how often, or it could be the wrong one. Newer records name the frame before each choice, which settles it, and hold what
    triggers were aimed at."""
    names, seen, wanted, place, shown = {}, Counter(), None, 0, []
    for n, f in enumerate(frames):
        learn(names, f)
        what = happened(f, names)
        shown.append(what)
        if what:
            seen[what] += 1
            if n == step:
                wanted, place = what, seen[what]
    if not wanted:
        return None
    same = [c for c in choices if chosen(c, seats) == wanted]
    if not any("frame" in c for c in choices):
        return same[place - 1]["n"] if len(same) == seen[wanted] else None
    before = max((n for n in range(step) if shown[n] == wanted), default=-1)
    found = [c["n"] for c in same if before <= c.get("frame", -1) < step]
    if found or wanted[2] != "ability":
        return found[-1] if found else None
    # a trigger: nobody chose to have it, but perhaps its target or mode. Several at once can't be told apart
    start = end = step
    while start and frames[start - 1].get("kind") == "ability":
        start -= 1
    while end + 1 < len(frames) and frames[end + 1].get("kind") == "ability":
        end += 1
    if shown[start:end + 1].count(wanted) > 1:
        return None
    first = start - 1 - (start > 0 and frames[start - 1].get("kind") == "resolve")      # what resolves names the frame before it
    seat, turn, _, card = wanted
    return next((c["n"] for c in choices if c["decision"] == "choose" and c.get("choose_kind") in ("target", "mode") and "play" not in c
                 and first <= c.get("frame", -1) < step and seats.get(c["seat"]) == seat and c["state"].get("turn") == turn
                 and (c.get("source") or {}).get("name") == card), None)


class Reviews:
    def __init__(self, library):
        self.library = library

    def match_id(self, app_id):
        """The database's id of a match the app shows, bringing it in first if it is new."""
        source, _, key = app_id.partition(":")
        if source == "forge" and key.isdigit():
            g = self.library.app.one("SELECT seed FROM games WHERE id=? AND status='done'", int(key))
            found = f"forge:{key}-{g['seed']}" if g else ""
        else:
            found = app_id
        for again in (True, False):
            if found and self.library.one("SELECT 1 FROM matches WHERE id=?", found):
                return found
            if found and again:
                self.library.sync()
        raise HTTPException(404, "This match is not in the database")

    def view(self, match_id):
        review = self.library.one("SELECT score FROM reviews WHERE match_id=?", match_id)
        notes = self.library.all("SELECT id,kind,text,better,seat,step,turn,moment FROM notes WHERE match_id=? ORDER BY step IS NOT NULL, step, id", match_id)
        for n in notes:
            n["about"] = json.loads(n.pop("moment")).get("text")
        return {"score": review and review["score"], "notes": notes}

    def score(self, match_id, score):
        with self.library.lock:
            if score is None:
                self.library.con.execute("DELETE FROM reviews WHERE match_id=?", (match_id,))
            else:
                self.library.con.execute("INSERT OR REPLACE INTO reviews VALUES(?,?,?)", (match_id, score, time.time()))

    def save(self, app_id, match_id, note, note_id=None):
        if not note.text.strip() and not note.better.strip():
            raise HTTPException(400, "Write something first")
        match = self.library.matches.get(app_id)
        if not match:
            raise HTTPException(404, "Not found")
        frames = match["replay"]["frames"]
        if (note.step or 0) >= len(frames) or (note.seat or 0) >= len(match["replay"]["seats"]):
            raise HTTPException(400, "That moment is not in this match")
        row = {"match_id": match_id, "kind": note.kind, "text": note.text.strip(), "better": note.better.strip(), "seat": note.seat,
               "step": note.step, "turn": None, "choice": None, "moment": "{}", "changed": time.time()}
        if note.step is not None:
            f, names = frames[note.step], names_at(frames, note.step)
            moment = {"kind": f.get("kind"), "text": f.get("text"), "phase": f.get("phase"), "active": f.get("active"), "seat": f.get("seat"),
                      "cards": [names[i] for i in map(str, f.get("focus") or []) if names.get(i)], "why": f.get("why")}
            row.update(turn=f.get("turn"), moment=json.dumps(moment, ensure_ascii=False), choice=self._choice(match_id, frames, note.step))
        with self.library.lock:
            if note_id is None:
                self.library._insert("notes", {**row, "created": row["changed"]})
            elif not self.library.con.execute(f"UPDATE notes SET {','.join(k + '=?' for k in row)} WHERE id=? AND match_id=?",
                                              [*row.values(), note_id, match_id]).rowcount:
                raise HTTPException(404, "That note is gone")

    def _choice(self, match_id, frames, step):
        record = self.library.one("SELECT data FROM records WHERE match_id=? AND kind='choices'", match_id)
        if not record:
            return None
        seats = {s["record_name"]: s["seat"] for s in self.library.all("SELECT record_name, seat FROM seats WHERE match_id=?", match_id)}
        return choice_of(frames, step, lines(record["data"])[1:], seats)


def routes(reviews):
    router = APIRouter(prefix="/api/matches/{app_id}/review")

    @router.get("")
    def view(app_id: str):
        return reviews.view(reviews.match_id(app_id))

    @router.put("")
    def score(app_id: str, body: Score):
        match_id = reviews.match_id(app_id)
        reviews.score(match_id, body.score)
        return reviews.view(match_id)

    @router.post("/notes", status_code=201)
    def add(app_id: str, body: Note):
        match_id = reviews.match_id(app_id)
        reviews.save(app_id, match_id, body)
        return reviews.view(match_id)

    @router.put("/notes/{note_id}")
    def change(app_id: str, note_id: int, body: Note):
        match_id = reviews.match_id(app_id)
        reviews.save(app_id, match_id, body, note_id)
        return reviews.view(match_id)

    @router.delete("/notes/{note_id}")
    def remove(app_id: str, note_id: int):
        match_id = reviews.match_id(app_id)
        with reviews.library.lock:
            reviews.library.con.execute("DELETE FROM notes WHERE id=? AND match_id=?", (note_id, match_id))
        return reviews.view(match_id)
    return router
