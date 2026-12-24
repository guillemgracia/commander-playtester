"""End-to-end check of a running engine: python3 smoke_test.py <baseUrl> <folder of .dck files> [ai of the first seat]"""
import gzip, json, sys, time, glob, os, urllib.request, urllib.error
base, d = sys.argv[1], sys.argv[2]
op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
def call(m, p, b=None):
    r = urllib.request.Request(base + p, method=m, data=json.dumps(b).encode() if b is not None else None)
    try:
        with op.open(r, timeout=30) as x: raw, code = x.read().decode(), x.status
    except urllib.error.HTTPError as e: raw, code = e.read().decode(), e.code
    except OSError as e: raw, code = repr(e), 0   # not listening yet
    try: return code, json.loads(raw)
    except ValueError: return code, raw
for _ in range(120):
    code, h = call("GET", "/health")
    if code == 200: break
    time.sleep(1)
print("health", h)
decks = [open(p, encoding="utf-8").read() for p in sorted(glob.glob(os.path.join(glob.escape(d), "*.dck")))[:4]]
print("check ok deck", call("POST", "/check", {"dck": decks[0]}))
print("check bad card", call("POST", "/check", {"dck": decks[0] + "\n[Main]\n1 Not A Real Card\n1 Fire // Ice\n1 Mana Clash\n1 Ringsight\n1 Delver of Secrets"}))
seats = [{"name": f"Player {i}", "dck": x} for i, x in enumerate(decks)]
if len(sys.argv) > 3: seats[0]["ai"] = sys.argv[3]
print("bad request", call("POST", "/games", {"id": "x", "seed": 1, "seats": seats[:3]}))
print("missing", call("GET", "/games/nope"))
for gid, seed in (("cancel-me", 5), ("smoke", 6)):
    call("DELETE", "/games/" + gid)
    print("start", call("POST", "/games", {"id": gid, "seed": seed, "timeout_s": 300, "seats": seats}))
for _ in range(60):
    if call("GET", "/games/cancel-me")[1]["status"] == "running": break
    time.sleep(1)
time.sleep(3)
print("running?", call("GET", "/games/cancel-me")[1]["status"])
print("cancel", call("DELETE", "/games/cancel-me"), call("GET", "/games/cancel-me"))
t = time.time()
while time.time() - t < 330:
    r = call("GET", "/games/smoke")[1]
    if r["status"] in ("done", "failed"): break
    time.sleep(2)
res = r["result"] or {}
print("result", r["status"], r["error"], {k: v for k, v in res.items() if k != "seats"})
for s in res.get("seats", []): print("  ", {k: v for k, v in s.items() if k != "casts"})
code, log = call("GET", "/games/smoke/log")
print("log", code, str(log)[:400])
with op.open(base + "/games/smoke/replay", timeout=30) as x: replay = x.read()
frames = gzip.decompress(replay).decode().strip().split("\n")
print("replay", x.status, x.headers["Content-Type"], len(replay), "bytes", len(frames) - 1, "frames")
print("no replay", call("GET", "/games/nope/replay"))
sys.exit(0 if r["status"] == "done" else 1)
