"""The prompts that have an AI read transcripts, as versions that change without a new image.

A version never changes once it exists, so a game that says which one read it stays comparable. Two kinds are listed for each prompt:
- v1, v2...: from `web/prompts` in the repository. The image brings a copy, and the app looks there for new ones. `index.json` says what
  each one changes and which one is the standard.
- own 1, own 2...: what the person wrote in the app.
Without a choice of the person the standard is used, also when a new one arrives. A choice stays until they change it.

The format of the answers is not part of a prompt: it is the JSON schema in videos.py, reconstruct.py and corrections.py.
"""
import hashlib
import json
import logging
import re
import threading
import time
from pathlib import Path

import httpx
from fastapi import APIRouter
from pydantic import BaseModel, Field

from .decks import DeckError

log = logging.getLogger("prompts")

BUNDLED = Path(__file__).parent.parent / "prompts"
FOLDER = "web/prompts"      # in the repository
EVERY = 15 * 60             # seconds between two looks at GitHub
SHORTEST, LONGEST = 200, 30_000      # characters

MATERIAL = {"title": "The video's title", "description": "The video's description", "decklists": "The cards of the decklists linked there"}
WHOLE = {**MATERIAL, "transcript": "The whole transcript"}
KINDS = {
    "synthesis": {"label": "Reading a transcript", "about": "Sent once for every game. The whole transcript goes in one request.", "fields": WHOLE, "words": ()},
    "reconstruction": {"label": "Rebuilding a failed game", "about": "Sent for each part of the transcript, when a game did not pass and much of it is missing.", "words": ("evidence",),
                       "fields": {**MATERIAL, "players": "The players and their commanders", "order": "The turn order", "earlier": "The plays of the first reading", "wrong": "What did not fit in that reading",
                                  "table": "What everybody has on the battlefield before this part", "last": "The last plays before this part", "before": "The end of the part before", "part": "The part of the transcript to read"}},
    "correction": {"label": "Correcting single plays", "about": "Sent after the judge and Forge have found something that does not fit.", "words": ("evidence",),
                   "fields": {**WHOLE, "list": "The plays so far, numbered", "findings": "What the judge and Forge found"}},
}
FIELD = re.compile(r"\{\{\s*(\w+)\s*\}\}")


def fill(text, values):
    """Puts the material in. In one go, so that nothing inside the material is taken for a placeholder."""
    return FIELD.sub(lambda m: str(values[m[1]]), text)


def check(kind, text):
    """Raises a DeckError when a game could not be read with this text."""
    if not SHORTEST <= len(text) <= LONGEST: raise DeckError(f"A prompt has {SHORTEST} to {LONGEST:,} characters, and this one has {len(text):,}")
    fields, found = KINDS[kind]["fields"], FIELD.findall(text)
    def names(x): return ", ".join("{{" + f + "}}" for f in x)
    if missing := [f for f in fields if f not in found]: raise DeckError(f"The prompt lacks {names(missing)}, which the app replaces with the material")
    if unknown := [f for f in dict.fromkeys(found) if f not in fields]: raise DeckError(f"The app does not know {names(unknown)}")
    if twice := [f for f in fields if found.count(f) > 1]: raise DeckError(f"{names(twice)} may be there only once")
    if lost := [w for w in KINDS[kind]["words"] if w not in FIELD.sub("", text)]: raise DeckError(f'The prompt has to explain "{lost[0]}", because the app only believes plays that come with it')


class Unusable(Exception):
    """The prompts in the repository can't be read or used now."""


class Prompts:
    def __init__(self, db, bundled=BUNDLED):
        self.db, self.lock = db, threading.RLock()
        self.looked, self.problem = 0, None
        index = (bundled / "index.json").read_bytes()
        mark = hashlib.sha256(index).hexdigest()
        # the standard that GitHub gave stays after a restart, until an image brings another index
        self.take(json.loads(index), lambda kind, name: (bundled / kind / f"{name}.md").read_text(encoding="utf-8"), standard=db.get_setting("prompts_image") != mark)
        db.set_setting("prompts_image", mark)

    # ----- versions

    def get(self, kind, name):
        return self.db.one("SELECT * FROM prompts WHERE kind=? AND name=?", kind, name)

    def add(self, kind, name, text, note):
        self.db.run("INSERT INTO prompts(kind,name,text,note,created) VALUES(?,?,?,?,?) ON CONFLICT(kind,name) DO UPDATE SET note=excluded.note", kind, name, text, note[:500], time.time())

    def take(self, index, read, standard=True):
        """Stores the versions of an index that are new, and what it calls the standard. One that can't be used changes nothing."""
        bad = []
        for kind in KINDS:
            try:
                row = index[kind]
                for name, note in row["versions"].items():
                    if not re.fullmatch(r"v\d{1,4}", name): raise DeckError(f"{name} is not a name for a version")
                    old = self.get(kind, name)
                    text = old["text"] if old else read(kind, name).strip()
                    if not old: check(kind, text)
                    self.add(kind, name, text, str(note))
                if not self.get(kind, row["standard"]): raise DeckError(f"there is no {row['standard']}")
                if standard or not self.standard(kind): self.set(kind, standard=row["standard"])
            except (DeckError, KeyError, TypeError, AttributeError, OSError) as e:
                bad.append(f"{KINDS[kind]['label']}: {e if isinstance(e, DeckError) else 'index.json or a file is not complete'}")
        if bad: raise Unusable("; ".join(bad))

    def state(self, kind):
        """{"standard", "chosen": the person's choice or None, "before": what was used before, "then": the standard when they chose}"""
        return self.db.get_setting("prompts", {}).get(kind, {})

    def set(self, kind, **new):
        with self.lock:
            now = self.state(kind)
            after = {**now, **new}
            used, uses = (s.get("chosen") or s.get("standard") for s in (now, after))
            if used and used != uses: after["before"] = used
            self.db.set_setting("prompts", {**self.db.get_setting("prompts", {}), kind: after})

    def standard(self, kind): return self.state(kind).get("standard")

    def active(self, kind):
        """The name of the version that the next game gets."""
        s = self.state(kind)
        return s.get("chosen") or s["standard"]

    def text(self, kind, name):
        """Of a version, or of the one in use when it is gone."""
        return (self.get(kind, name) or self.get(kind, self.active(kind)))["text"]

    # ----- the person

    def use(self, kind, name):
        """Uses this version from the next game on. The standard is followed, so a later standard takes over by itself."""
        if not self.get(kind, name): raise DeckError("That version does not exist")
        standard = self.standard(kind)
        self.set(kind, chosen=None if name == standard else name, then=standard)

    def write(self, kind, text, note):
        """Keeps the person's text as a new version and uses it. Returns its name."""
        text = text.replace("\r\n", "\n").strip()
        check(kind, text)
        with self.lock:
            same = self.db.one("SELECT name FROM prompts WHERE kind=? AND text=?", kind, text)
            if same: name = same["name"]
            else:
                name = "own " + str(1 + max([0, *(int(r["name"][4:]) for r in self.db.all("SELECT name FROM prompts WHERE kind=? AND name LIKE 'own %'", kind))]))
                self.add(kind, name, text, note.strip())
            self.use(kind, name)
        return name

    # ----- GitHub

    def look(self, base, repo, branch, token, force=False):
        """Fetches the versions that are new in the repository."""
        if not token or not force and time.time() < self.looked + EVERY: return
        self.looked = time.time()

        def read(path):
            try: r = httpx.get(f"{base}/repos/{repo}/contents/{FOLDER}/{path}", params={"ref": branch}, timeout=30,
                               headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github.raw+json"})
            except httpx.HTTPError as e: raise Unusable("GitHub could not be reached") from e
            if r.status_code != 200:
                raise Unusable({401: "GitHub does not accept GITHUB_TOKEN", 403: "GITHUB_TOKEN may not read the repository now", 404: f"There is no {FOLDER} in {repo}, or GITHUB_TOKEN may not read it"}.get(
                    r.status_code, f"GitHub answered with error {r.status_code}"))
            return r.text
        try:
            try: index = json.loads(read("index.json"))
            except ValueError as e: raise Unusable("index.json is not valid") from e
            self.take(index, lambda kind, name: read(f"{kind}/{name}.md"))
            self.problem = None
        except Unusable as e:
            self.problem = str(e)
            log.warning("prompts: %s", e)

    # ----- which version read what

    def result(self, video, kind, names, model, game, passed):
        """One finished reading, so that versions can be compared. `names` has the versions that took part."""
        turns = {p["turn"] for p in game["plays"]}
        self.db.run("INSERT INTO readings(video,kind,prompt,prompts,model,plays,lands,turns,empty,passed,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)", video, kind, names[kind], json.dumps(names), model,
                    len(game["plays"]), sum(p["action"] == "land" for p in game["plays"]), game["turns"], max(0, max([game["turns"], *turns]) - len(turns)), int(passed), time.time())

    def view(self, github):
        out = []
        for kind, k in KINDS.items():
            s, rows = self.state(kind), self.db.all("SELECT name, note, text, created FROM prompts WHERE kind=? ORDER BY created DESC, rowid DESC", kind)
            column = "json_extract(prompts, '$.correction')" if kind == "correction" else "prompt"
            where = "json_extract(prompts, '$.correction') IS NOT NULL" if kind == "correction" else f"kind='{kind}'"
            results = {r["name"]: r for r in self.db.all(f"SELECT {column} name, COUNT(*) games, SUM(passed) passed, AVG(plays) plays, AVG(lands) lands, AVG(empty) empty FROM readings WHERE {where} GROUP BY 1")}
            for r in rows: r["results"] = results.get(r["name"])
            out.append({"id": kind, **{x: k[x] for x in ("label", "about", "fields")}, "active": self.active(kind), "standard": s["standard"], "before": s.get("before"),
                        "newer": s["standard"] if s.get("chosen") and s.get("then") != s["standard"] else None, "versions": rows})
        return {"prompts": out, "github": github, "looked": self.looked or None, "problem": self.problem}


class Text(BaseModel):
    text: str = Field(max_length=200_000)
    note: str = Field("", max_length=300)


class Choice(BaseModel):
    name: str = Field(max_length=20)


def routes(prompts, look, github):
    """`look` asks GitHub now, `github` says whether the app has a token for it."""
    router = APIRouter(prefix="/api/prompts")

    def known(kind):
        if kind not in KINDS: raise DeckError("The app does not have that prompt")
        return kind

    @router.get("")
    def view():
        return prompts.view(github())

    @router.post("/look")
    def look_now():
        if not github(): raise DeckError("Looking for new versions needs GITHUB_TOKEN. Set it in Portainer")
        look(force=True)
        return prompts.view(True)

    @router.post("/{kind}", status_code=201)
    def write(kind: str, body: Text):
        return {"name": prompts.write(known(kind), body.text, body.note)}

    @router.put("/{kind}")
    def use(kind: str, body: Choice):
        prompts.use(known(kind), body.name)
        return {"ok": True}

    return router
