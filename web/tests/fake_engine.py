"""Stand-in for the Forge engine: same HTTP contract, made-up results. Tests only."""
import json
import random
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GAMES = {}
UNKNOWN = {"Card Forge Lacks"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, kind="application/json"):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            return self.send(200, {"ok": True, "forge_version": "fake", "ais": ["heuristic", "mc"], "workers": 4,
                                   "ai_details": [{"id": "heuristic", "label": "Forge standard", "description": "Fast."},
                                                  {"id": "mc", "label": "Forge look-ahead", "description": "Slower."}]})
        gid = self.path.split("/")[2]
        if gid not in GAMES:
            return self.send(404, {})
        g = GAMES[gid]
        if self.path.endswith("/log"):
            return self.send(200, f"Fake game {gid}\nTurn 1: ...", "text/plain")
        if time.time() < g["ends"]:
            return self.send(200, {"status": "running", "error": None, "result": None})
        self.send(200, {"status": "done", "error": None, "result": g["result"]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/check":
            names = re.findall(r"^\d+ (.+)$", body["dck"], re.M)
            return self.send(200, {"unsupported": [n for n in names if n in UNKNOWN]})
        rng = random.Random(body["seed"])
        GAMES[body["id"]] = {"ends": time.time() + 0.2, "result": {
            "winner": rng.choice([0, 1, 2, 3, 3, None]), "turns": rng.randint(6, 16), "duration_s": 41.0,
            "timed_out": rng.random() < .05,
            "seats": [{"commander_cast_turn": rng.randint(3, 7), "mulligans": rng.randint(0, 1),
                       "lands_by_turn_5": rng.randint(3, 5), "eliminated_turn": None, "own_turns": rng.randint(5, 12),
                       "mana_screw": rng.random() < .2, "mana_flood": rng.random() < .2} for _ in range(4)]}}
        self.send(202, {})

    def do_DELETE(self):
        GAMES.pop(self.path.split("/")[2], None)
        self.send(200, {})


def serve(port):
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    serve(int(sys.argv[1])).serve_forever()
