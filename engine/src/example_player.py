"""A deliberately simple outside player, to copy when writing your own: python3 example_player.py [port]

Plays a land, then the first thing Forge's AI agrees with; attacks the opponent with the least life with everything
that has 3 or more power; blocks when the blocker survives and kills the attacker.
"""
import json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def decide(q):
    me = q["seat"]
    if q["decision"] == "mulligan":
        lands = sum("Land" in c.get("type", "") for c in q["state"]["hand"])
        return {"keep": 2 <= lands <= 5 or len(q["state"]["hand"]) <= 5}
    if q["decision"] == "play":
        lands = [o for o in q["options"] if o.get("kind") == "land"]
        good = [o for o in q["options"] if o.get("forge_would_play")]
        return {"choice": (lands or good or q["options"])[0]["id"]}
    if q["decision"] == "attack":
        life = {p["name"]: p["life"] for p in q["state"]["players"] if p["name"] != me}
        players = [d for d in q["defenders"] if d["id"].startswith("player:")]
        weakest = min(players, key=lambda d: life[d["name"]])
        return {"attacks": {str(c["id"]): weakest["id"] for c in q["attackers"]
                            if c["power"] >= 3 and weakest["id"] in c["can_attack"]}}
    # Block only where the blocker survives and kills the attacker.
    blocks, attackers = {}, {str(a["id"]): a for a in q["attackers"]}
    for b in q["blockers"]:
        for i in b["can_block"]:
            a = attackers[i]
            if i not in blocks.values() and b["power"] >= a["toughness"] and b["toughness"] > a["power"]:
                blocks[str(b["id"])] = i
                break
    return {"blocks": blocks}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        raw = json.dumps(decide(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("", int(sys.argv[1]) if len(sys.argv) > 1 else 9000), Handler).serve_forever()
