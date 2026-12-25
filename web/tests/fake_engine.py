"""Stand-in for the Forge engine: same HTTP contract, made-up results. Tests only."""
import gzip
import json
import random
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GAMES, RECORDS = {}, {}
RECORDS_OF_VIDEOS = gzip.compress(b'{"type": "game"}')
UNKNOWN = {"Card Forge Lacks"}
WEAK = {"Ghostway"}


def replay(dck):
    """One card played, with everything a real replay can hold."""
    names = re.findall(r"^\d+ ([^|\n]+)", dck, re.M)[:12]
    seats = ["Seat1", "Seat2", "Seat3", "Seat4"]
    cards = {f"{s}{i}": {"name": n, "type": "Artifact"} for s in range(4) for i, n in enumerate(names * 4)}
    zones = {"stack": []}
    for s in range(4):
        ids = [{"id": f"{s}{i}"} for i in range(len(names) * 4)]
        zones.update({f"{s}/{z}": [] for z in ("battlefield", "graveyard", "exile")})
        zones.update({f"{s}/command": ids[:1], f"{s}/hand": ids[1:4], f"{s}/library": ids[4:]})
    f = {"turn": 1, "phase": "MAIN1", "active": 0, "seat": 0, "focus": ["01"], "cards": {}, "zones": {}, "players": {}}
    frames = [{**f, "kind": "start", "text": "The game begins", "cards": cards, "zones": zones, "players": {str(s): {"life": 40} for s in range(4)}},
              {**f, "kind": "cast", "text": "Seat1 casts it", "why": {"text": "It beat Seat2's best card", "others": [{"name": "Waiting", "why": "5 points behind Seat1"}]}, "zones": {"0/hand": zones["0/hand"][1:], "stack": [{"id": "01"}]}},
              {**f, "kind": "resolve", "text": "It resolves", "zones": {"stack": [], "0/hand": zones["0/hand"][1:2], "0/battlefield": [{"id": "01", "tapped": True, "counters": {"charge": 2}}, {"id": "t1", "pt": "1/1", "attacking": 2}, {"id": "03", "attached_to": "t1"}]},
               "cards": {"t1": {"name": "Soldier", "type": "Creature - Soldier", "token": True}}},
              {**f, "kind": "move", "text": "Seat2 exiles a card", "zones": {"1/exile": zones["1/hand"][:1], "1/hand": zones["1/hand"][1:]}, "players": {"1": {"life": 31, "poison": 2, "commander_damage": {"Boss": 9}}}}]
    lines = [{"type": "replay", "v": 1, "seats": seats, "winner": 0, "turns": 1, "unknown": []}, *frames]
    return gzip.compress("\n".join(json.dumps(x) for x in lines).encode())


def record(body, result, key):
    """One spell for each seat, in the training format."""
    seats = [{"name": f"Seat{i + 1}", "player": s["ai"], "deck": re.search("Name=(.*)", s["dck"])[1], "commander": ["Hylda of the Icy Crown"],
              "decklist": {"Sol Ring": 1, "Island": 98}} for i, s in enumerate(body["seats"])]
    w = result["winner"]
    head = {"type": "game", "v": 1, "id": key, "source": "forge", "format": "commander", "seats": seats, "winner": None if w is None else f"Seat{w + 1}",
            "turns": result["turns"], "finished": not result["timed_out"]}
    choices = [{"type": "choice", "n": i + 1, "seat": f"Seat{i + 1}", "decision": "play", "state": {"turn": 1, "active": "Seat3"},
                "options": [{"id": 0, "kind": "pass"}, {"id": 1, "kind": "spell", "card": s["casts"][0][1]}], "chosen": 1} for i, s in enumerate(result["seats"])]
    return gzip.compress("\n".join(json.dumps(x) for x in [head, *choices]).encode())


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, kind="application/json"):
        data = body if isinstance(body, bytes) else body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            return self.send(200, {"ok": True, "forge_version": "fake", "ais": ["heuristic", "mc"], "workers": 4, "rebuilds": 1, "revision": "abc123",
                                   "ai_details": [{"id": "heuristic", "label": "Forge standard", "description": "Fast."},
                                                  {"id": "mc", "label": "Forge look-ahead", "description": "Slower."}]})
        if self.path == "/records":
            return self.send(200, {"records": [{"key": k, "time": time.time()} for k in RECORDS]})
        if self.path.startswith("/records/"):
            raw = RECORDS.get(self.path.split("/")[2])
            return self.send(200, raw, "application/gzip") if raw else self.send(404, {})
        gid = self.path.split("/")[2]
        if gid not in GAMES:
            return self.send(404, {})
        g = GAMES[gid]
        if self.path.endswith("/log"):
            return self.send(200, f"Fake game {gid}\nTurn 1: ...", "text/plain")
        if self.path.endswith("/record"):
            return self.send(200, RECORDS_OF_VIDEOS, "application/gzip")
        if self.path.endswith("/replay"):
            return self.send(200, g["replay"], "application/gzip")
        if time.time() < g["ends"]:
            return self.send(200, {"status": "running", "error": None, "result": None})
        self.send(200, {"status": "done", "error": None, "result": g["result"]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/check":
            names = re.findall(r"^\d+ (.+)$", body["dck"], re.M)
            return self.send(200, {"unsupported": [n for n in names if n in UNKNOWN], "weak": [n for n in names if n in WEAK]})
        if self.path == "/rebuild":
            plays = [p for t in body["turns"] for p in t["plays"]]
            GAMES[body["id"]] = {"ends": 0, "replay": replay(body["seats"][0]["dck"]), "body": body, "result": {
                "status": "ok", "remarks": ["Seat2 is out in turn 2 of the list, but still had 31 life in the rebuilt game."],
                "plays": [{"index": p["index"], "state": "adjusted", "frame": min(i + 1, 3), "notes": ["Seat1 had no mana for it."]} for i, p in enumerate(plays)],
                "guesses": {"lands": 1, "targets": 0, "cards_placed": 2, "turns_added": 0, "without_mana": 0}, "corrections": {"life": 1, "cards": 0}}}
            return self.send(202, {})
        rng = random.Random(body["seed"])
        GAMES[body["id"]] = {"ends": time.time() + 0.2, "replay": replay(body["seats"][0]["dck"]), "result": {
            "winner": rng.choice([0, 1, 2, 3, 3, None]), "turns": rng.randint(6, 16), "duration_s": 41.0,
            "timed_out": rng.random() < .05,
            "seats": [{"commander_cast_turn": rng.randint(3, 7), "mulligans": rng.randint(0, 1),
                       "lands_by_turn_5": rng.randint(3, 5), "eliminated_turn": None, "own_turns": rng.randint(5, 12),
                       "mana_screw": rng.random() < .2, "mana_flood": rng.random() < .2,
                       "casts": [[1, f"Spell {rng.randrange(1000)}"]]} for _ in range(4)]}}
        key, result = f"{rng.getrandbits(128):032x}", GAMES[body["id"]]["result"]
        RECORDS[key] = record(body, result, key)
        result.update(record=key, forge_version="fake", engine_revision="abc123")
        self.send(202, {})

    def do_DELETE(self):
        GAMES.pop(self.path.split("/")[2], None)
        self.send(200, {})


def serve(port):
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    serve(int(sys.argv[1])).serve_forever()
