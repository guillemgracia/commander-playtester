"""Write bake-off pods: random precon tables, each table replayed once per seat with the candidate brain rotating."""
import argparse, glob, os, random
p = argparse.ArgumentParser()
p.add_argument("--decks", required=True); p.add_argument("--brain", required=True)
p.add_argument("--tables", type=int, required=True); p.add_argument("--seed", type=int, default=1)
p.add_argument("--shards", type=int, default=1); p.add_argument("--out", required=True)
p.add_argument("--one-seat", action="store_true", help="play each table once, not once per seat")
a = p.parse_args()
decks = sorted(glob.glob(os.path.join(glob.escape(a.decks), "*.dck")))
rng = random.Random(a.seed); rows = []
for t in range(a.tables):
    pod, seed = rng.sample(decks, 4), rng.randrange(1 << 31)
    for seat in ([t % 4] if a.one_seat else range(4)):
        brains = ["heuristic"] * 4; brains[seat] = a.brain
        rows.append("\t".join([f"{a.brain.replace(':', '-')}_t{t:04d}_s{seat + 1}", str(seed), *pod, *brains]))
os.makedirs(a.out, exist_ok=True)
for s in range(a.shards):
    with open(f"{a.out}/pods{s}.tsv", "w") as f: f.write("\n".join(rows[s::a.shards]) + "\n")
print(len(rows), "pods")
