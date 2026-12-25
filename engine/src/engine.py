"""HTTP front for the Forge simulation: one game per request, played by a pool of warm PodRunner processes."""
import collections, gzip, json, os, queue, re, shutil, subprocess, threading, time, unicodedata, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

import parse_log, score_player

HERE = os.path.dirname(os.path.abspath(__file__))
FORGE = os.environ.get("FORGE_HOME", "/opt/forge")
LAB = os.environ.get("ENGINE_HOME", os.path.dirname(HERE))
DATA = os.path.abspath(os.environ.get("DATA_DIR", "/data"))
WORKERS = int(os.environ.get("WORKERS", "2"))
HEAP = os.environ.get("HEAP", "2500m")
PORT = int(os.environ.get("PORT", "8081"))
VERSION = os.environ.get("FORGE_VERSION", "2.0.16")
REVISION = os.environ.get("ENGINE_REVISION") or None   # the git commit of the image, since our own changes affect play too
JAR = f"forge-gui-desktop-{VERSION}-jar-with-dependencies.jar"


def load_ais():
    """Forge's own AIs from ais.json, narrowed and ordered by AIS, then the outside ones from EXTERNAL_AIS."""
    with open(os.path.join(LAB, "ais.json"), encoding="utf-8") as f:
        built_in = {a["id"]: a for a in json.load(f)}
    wanted = [x.strip() for x in os.environ.get("AIS", "heuristic,mc,score").split(",") if x.strip()]
    if any(x not in built_in for x in wanted):
        raise SystemExit(f"AIS may only name {', '.join(built_in)}")
    ais = {x: built_in[x] for x in wanted}
    for a in json.loads(os.environ.get("EXTERNAL_AIS") or "[]"):
        if a["id"] in built_in or not re.match(r"https?://\S+$", a["url"]):
            raise SystemExit(f"EXTERNAL_AIS: {a['id']!r} needs its own id and an http(s) url")
        ais[a["id"]] = {"id": a["id"], "brain": "remote:" + a["url"], "label": a.get("label", a["id"]),
                        "description": a.get("description", "An outside player.")}
    if not ais:
        raise SystemExit("no AI is configured")
    return ais


AIS = load_ais()
CARDS = os.path.join(DATA, "cards.txt")
RECORD = os.environ.get("RECORD", "1") not in ("", "0", "false")   # keep every choice as training data
REBUILDS = 2   # raise it when video games would now be rebuilt better: the app then has them all rebuilt again
REPLAYS = os.environ.get("REPLAYS", "1") not in ("", "0", "false")   # write each game down so it can be watched
MAX_BODY = 4 << 20

games, lock, jobs = {}, threading.Lock(), queue.Queue()
ready = threading.Event()
starting = threading.Lock()   # one Forge at a time: two creating their profile folders at once can fail


def folder(g):
    return os.path.join(DATA, "games", g["key"])


def log_path(g):
    return os.path.join(DATA, "logs", g["key"] + ".log.gz")


def replay_path(g):
    return os.path.join(DATA, "logs", g["key"] + ".replay.jsonl.gz")


def rebuilt_path(g):
    """The choices of a rebuilt video game. They are kept apart from the records of real playtests: hands in it are guesses."""
    return os.path.join(DATA, "logs", g["key"] + ".jsonl.gz")


def record_path(key):
    return os.path.join(DATA, "records", key + ".jsonl.gz")


def records():
    """Every recorded game that is kept, also of games that were deleted: [{key, time}], oldest first."""
    with os.scandir(os.path.join(DATA, "records")) as files:
        found = [{"key": f.name.removesuffix(".jsonl.gz"), "time": f.stat().st_mtime} for f in files if f.name.endswith(".jsonl.gz")]
    return sorted(found, key=lambda r: r["time"])


def save(g):
    path = os.path.join(folder(g), "state.json")
    with open(path + ".tmp", "w") as f:
        json.dump(g, f)
    os.replace(path + ".tmp", path)


def update(g, **kw):
    """Apply a change unless the game was cancelled meanwhile (its id may already belong to a newer game)."""
    with lock:
        if games.get(g["id"]) is g:
            g.update(kw)
            save(g)


class Worker(threading.Thread):
    def __init__(self, n):
        super().__init__(daemon=True)
        self.n, self.proc, self.current = n, None, None
        self.errors = collections.deque(maxlen=25)   # the last lines Forge wrote to stderr

    def start_runner(self):
        with starting:
            cmd = ["java", f"-Xmx{HEAP}", "-XX:+UseSerialGC", "-Dfile.encoding=UTF-8", "-Djava.awt.headless=true",
                   f"-Drecord={str(RECORD).lower()}", f"-Dreplay={str(REPLAYS).lower()}",
                   "-cp", f"{LAB}/build:{JAR}", "PodRunner", "-", os.path.join(DATA, "logs"), f"{LAB}/profiles", "900"]
            if not ready.is_set():
                cmd.append(CARDS)   # written before READY, so /check works as soon as /health is ok
            self.errors.clear()
            self.proc = subprocess.Popen(cmd, cwd=FORGE, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
            reader = threading.Thread(target=self.errors.extend, args=(self.proc.stderr,), daemon=True)
            reader.start()
            if not self.wait_for("READY"):
                reader.join(5)
                raise RuntimeError("Forge did not start. Its last messages:\n" + "".join(self.errors))
            ready.set()

    def wait_for(self, prefix):
        for line in self.proc.stdout:
            if line.startswith(prefix):
                return True
        self.proc.wait()   # stdout closed: make sure the next game gets a fresh process
        return False

    def run(self):
        while True:
            try:
                if self.proc is None or self.proc.poll() is not None:
                    self.start_runner()
                self.play(jobs.get())
            except Exception as e:  # keep the pool alive whatever one game does
                print(f"worker {self.n}: {type(e).__name__}: {e}", flush=True)
                time.sleep(2)

    def play(self, g):
        with lock:
            if games.get(g["id"]) is not g:
                return
            self.current = g
            g["status"] = "running"
            save(g)
        spec, log = g["spec"], log_path(g)
        try:
            if os.path.exists(log):
                os.remove(log)
            if "rebuild" in spec:
                return self.rebuild(g, log)
            decks = [os.path.join(folder(g), f"{i}.dck") for i in range(4)]
            row = [g["key"], str(spec["seed"]), *decks, *(AIS[a]["brain"] for a in spec["ais"]), str(spec["timeout_s"]), ",".join(spec["ais"])]
            self.proc.stdin.write("\t".join(row) + "\n")
            self.proc.stdin.flush()
            self.wait_for(f"POD {g['key']} ")
            if not os.path.exists(log):
                if games.get(g["id"]) is g:   # not cancelled
                    print(f"worker {self.n}: Forge stopped during a game. Its last messages:\n" + "".join(self.errors), flush=True)
                update(g, status="failed", error="The Forge process stopped before the game finished.")
                return
            recorded = RECORD and os.path.exists(os.path.join(DATA, "logs", g["key"] + ".jsonl.gz"))
            if recorded:
                os.replace(os.path.join(DATA, "logs", g["key"] + ".jsonl.gz"), record_path(g["key"]))
            r = parse_log.parse(log)
            if r["status"] == "error":
                update(g, status="failed", error=(r["error"] or "Forge error").split("\n")[0])
            else:
                r.update(id=g["id"], forge_version=VERSION, engine_revision=REVISION,
                         record=g["key"] if recorded else None)
                for s, name, ai in zip(r["seats"], spec["names"], spec["ais"]):
                    s["name"], s["brain"] = name, ai
                update(g, status="done", result=r)
        except Exception as e:
            update(g, status="failed", error=repr(e))
        finally:
            with lock:
                self.current = None


    def rebuild(self, g, log):
        self.proc.stdin.write("\t".join(["REBUILD", g["key"], str(g["spec"]["seed"]), os.path.join(folder(g), "script.json"), str(g["spec"]["timeout_s"])]) + "\n")
        self.proc.stdin.flush()
        self.wait_for(f"POD {g['key']} ")
        report = os.path.join(DATA, "logs", g["key"] + ".rebuild.json")
        if not os.path.exists(log) or not os.path.exists(report):
            if games.get(g["id"]) is g:   # not cancelled
                print(f"worker {self.n}: Forge stopped during a rebuild. Its last messages:\n" + "".join(self.errors), flush=True)
            return update(g, status="failed", error="The Forge process stopped before the game was rebuilt.")
        with open(report, encoding="utf-8") as f:
            result = json.load(f)
        os.remove(report)
        if result["status"] == "error":
            return update(g, status="failed", error=(parse_log.parse(log)["error"] or "Forge error").split("\n")[0])
        update(g, status="done", result={**result, "forge_version": VERSION, "engine_revision": REVISION})


workers = [Worker(i) for i in range(WORKERS)]


def fold(name):
    name = unicodedata.normalize("NFKD", name)
    return "".join(c for c in name if not unicodedata.combining(c)).replace("’", "'").lower().strip()


card_names = weak_names = None


def names_in(path):
    with open(path, encoding="utf-8") as f:
        return {fold(x) for x in f}


def check(dck):
    """The deck's cards that Forge lacks, and those its AI plays badly and so mostly leaves in hand."""
    global card_names, weak_names
    if card_names is None:
        card_names, weak_names = names_in(CARDS), names_in(CARDS + ".weak")
    missing, weak, section = [], [], None
    for line in dck.splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line.lower()
            continue
        m = re.match(r"\d+\s+([^|]+)", line)
        if m and section in ("[main]", "[commander]"):
            name = m.group(1).strip()
            known = {fold(name), fold(name.split(" // ")[0])}
            found = missing if not known & card_names else weak if known & weak_names else None
            if found is not None and name not in found:
                found.append(name)
    return {"unsupported": missing, "weak": weak}


def spec_of(body):
    seats = body["seats"]
    if not isinstance(seats, list) or len(seats) != 4:
        raise ValueError("seats must hold exactly 4 entries")
    ais = [s.get("ai") or next(iter(AIS)) for s in seats]
    for a in ais:
        if a not in AIS:
            raise ValueError(f"unknown ai {a!r}; choose from {list(AIS)}")
    for s in seats:
        if "[commander]" not in s["dck"].lower():
            raise ValueError("every deck needs a [Commander] section")
    timeout = int(body.get("timeout_s", 900))
    if not 10 <= timeout <= 7200:
        raise ValueError("timeout_s must be between 10 and 7200")
    return {"seed": int(body["seed"]), "timeout_s": timeout, "ais": ais,
            "names": [str(s.get("name", "")) for s in seats]}


def script_of(body):
    """A list of plays from a video, as docs/rebuild.md describes it: (spec, what Forge reads, decks)."""
    seats = body["seats"]
    if not isinstance(seats, list) or not 2 <= len(seats) <= 6:
        raise ValueError("seats must hold 2 to 6 entries")
    for s in seats:
        if "[commander]" not in s["dck"].lower():
            raise ValueError("every deck needs a [Commander] section")
    if not isinstance(body["turns"], list) or not isinstance(body["out"], list) or not -1 <= int(body["winner"]) < len(seats):
        raise ValueError("turns and out must be lists, and winner a seat or -1")
    for t in body["turns"]:
        if not -1 <= t["seat"] < len(seats) or any(not -1 <= p["seat"] < len(seats) for p in t["plays"]):
            raise ValueError("a play names a seat that does not exist")
    timeout = int(body.get("timeout_s", 300))
    if not 10 <= timeout <= 7200:
        raise ValueError("timeout_s must be between 10 and 7200")
    script = {"seats": [{"name": str(s.get("name", "")), "deck": f"{i}.dck"} for i, s in enumerate(seats)],
              "turns": body["turns"], "out": body["out"], "winner": int(body["winner"])}
    return {"rebuild": True, "seed": int(body.get("seed", 1)), "timeout_s": timeout, "names": [s["name"] for s in script["seats"]]}, script


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def reply(self, code, data, kind="application/json"):
        raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind if kind == "application/gzip" else kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            self.close_connection = True
            raise ValueError("request too large")
        return json.loads(self.rfile.read(n))

    def game_path(self):
        m = re.fullmatch(r"/games/([^/]+)(?:/(log|replay|record))?", self.path.split("?")[0])
        return (unquote(m.group(1)), m.group(2)) if m else (None, None)

    def do_GET(self):
        if self.path == "/health":
            with lock:
                busy = sum(w.current is not None for w in workers)
            return self.reply(200 if ready.is_set() else 503,
                              {"ok": ready.is_set(), "forge_version": VERSION, "ais": list(AIS),
                               "ai_details": [{k: a[k] for k in ("id", "label", "description")} for a in AIS.values()],
                               "workers": WORKERS, "busy": busy, "replays": REPLAYS, "rebuilds": REPLAYS and REBUILDS, "revision": REVISION})
        if self.path == "/records":
            return self.reply(200, {"records": records()})
        m = re.fullmatch(r"/records/([0-9a-f]{32})", self.path)
        if m:
            if not os.path.exists(record_path(m.group(1))):
                return self.reply(404, {"error": "no record"})
            with open(record_path(m.group(1)), "rb") as f:
                return self.reply(200, f.read(), "application/gzip")
        gid, part = self.game_path()
        with lock:
            g = dict(games[gid]) if gid in games else None
        if g is None:
            return self.reply(404, {"error": "not found"})
        if part == "replay":
            if g["status"] not in ("done", "failed") or not os.path.exists(replay_path(g)):
                return self.reply(404, {"error": "no replay"})
            with open(replay_path(g), "rb") as f:
                return self.reply(200, f.read(), "application/gzip")
        if part == "record":   # of a rebuilt game; those of playtests are under /records
            if "rebuild" not in g["spec"] or g["status"] != "done" or not os.path.exists(rebuilt_path(g)):
                return self.reply(404, {"error": "no record"})
            with open(rebuilt_path(g), "rb") as f:
                return self.reply(200, f.read(), "application/gzip")
        if part == "log":
            path = log_path(g)
            if not os.path.exists(path) or g["status"] not in ("done", "failed"):
                return self.reply(404, {"error": "no log yet"})
            return self.reply(200, readable(path, g["spec"]["names"]).encode(), "text/plain")
        self.reply(200, {"id": gid, "status": g["status"], "error": g.get("error"), "result": g.get("result")})

    def do_POST(self):
        try:
            b = self.body()
            if self.path == "/check":
                if not os.path.exists(CARDS):
                    return self.reply(503, {"error": "engine is still starting"})
                return self.reply(200, check(b["dck"]))
            if self.path not in ("/games", "/rebuild"):
                return self.reply(404, {"error": "not found"})
            gid, script = str(b["id"]), None
            if self.path == "/games":
                spec = spec_of(b)
            else:
                spec, script = script_of(b)
            if not gid:
                raise ValueError("id must not be empty")
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            return self.reply(400, {"error": f"{type(e).__name__}: {e}"})
        with lock:
            if gid in games:   # same id again: nothing new to start
                return self.reply(202, {"id": gid, "status": games[gid]["status"]})
            g = {"id": gid, "key": uuid.uuid4().hex, "status": "queued", "error": None, "result": None, "spec": spec}
            os.makedirs(folder(g))
            for i, s in enumerate(b["seats"]):
                with open(os.path.join(folder(g), f"{i}.dck"), "w", encoding="utf-8") as f:
                    f.write(s["dck"])
            if script:
                with open(os.path.join(folder(g), "script.json"), "w", encoding="utf-8") as f:
                    json.dump(script, f)
            games[gid] = g
            save(g)
        jobs.put(g)
        self.reply(202, {"id": gid, "status": "queued"})

    def do_DELETE(self):
        gid, _ = self.game_path()
        with lock:
            g = games.pop(gid, None)
            if g is None:
                return self.reply(404, {"error": "not found"})
            for w in workers:
                if w.current is g and w.proc:
                    w.proc.kill()   # the worker starts a fresh one
            shutil.rmtree(folder(g), ignore_errors=True)
        for path in (log_path(g), replay_path(g), rebuilt_path(g)):
            if os.path.exists(path):
                os.remove(path)
        self.reply(200, {"id": gid, "status": "cancelled"})


def readable(path, names):
    skip = {"META", "SEAT", "SNAP", "REMOTE", "PHASE", "MANA"}
    out = []
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f.read().split("\n"):
            kind, _, msg = line.partition("\t")
            if kind and kind not in skip:
                out.append(f"{kind.replace('_', ' ').capitalize()}: {parse_log.unescape(msg)}")
    label = {f"Seat{i + 1}": f"{n} (seat {i + 1})" if n else f"Seat {i + 1}" for i, n in enumerate(names)}
    return re.sub(r"\bSeat[1-4]\b", lambda m: label[m.group(0)], "\n".join(out)) + "\n"


def restore():
    """Reload known games after a restart and queue again whatever had not finished."""
    root = os.path.join(DATA, "games")
    for d in sorted(os.listdir(root)):
        try:
            with open(os.path.join(root, d, "state.json")) as f:
                g = json.load(f)
        except (OSError, ValueError):
            continue
        games[g["id"]] = g
        if g["status"] in ("queued", "running"):
            g["status"] = "queued"
            jobs.put(g)


if __name__ == "__main__":
    for d in ("games", "logs", "records"):
        os.makedirs(os.path.join(DATA, d), exist_ok=True)
    if "score" in AIS:
        score_player.serve()
    restore()
    for w in workers:
        w.start()
    print(f"engine on :{PORT}, {WORKERS} workers, Forge {VERSION}", flush=True)
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()
