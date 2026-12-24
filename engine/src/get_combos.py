"""Renews ../combos.txt from Commander Spellbook's public file: python3 get_combos.py [variants.json.gz already downloaded]

Keeps the combos that end the game by themselves: a win, a lock, or endless damage, life loss, mill, turns, combats or
creature tokens. Endless mana or triggers alone win nothing, and the combos that turn them into a win are listed too.
Leaves out combos of more than 4 cards, and those that need "any card that does X", because no name can be checked.
"""
import gzip, json, os, re, sys, urllib.request

URL = "https://json.commanderspellbook.com/variants.json.gz"   # the bulk file they ask programs to use
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "combos.txt")
WINS = re.compile(r"^(win the game|.*opponents? loses? the game|lock|(near-)?infinite (damage|combat damage|lifeloss|mill|turns|"
                  r"combat phases|creature tokens( with haste)?))$", re.I)


def reduce(variants):
    for v in variants:
        names = [u["card"]["name"] for u in v["uses"]]
        if (v["status"] == "OK" and v["legalities"]["commander"] and not v["spoiler"] and not v["requires"] and 2 <= len(names) <= 4
                and all(set("BH") & set(u["zoneLocations"]) for u in v["uses"])
                and any(WINS.match(p["feature"]["name"]) for p in v["produces"])):
            yield tuple(sorted(names))


def main():
    if len(sys.argv) > 1:
        with open(sys.argv[1], "rb") as f:
            raw = f.read()
    else:
        with urllib.request.urlopen(urllib.request.Request(URL, headers={"User-Agent": "commander-playtester"}), timeout=120) as r:
            raw = r.read()
    data = json.loads(gzip.decompress(raw))
    found = set(reduce(data["variants"]))
    # A combo that contains a smaller one adds nothing.
    kept = [c for c in found if not any(set(s) < set(c) for s in subsets(c) if s in found)]
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(f"# Combos from Commander Spellbook, https://commanderspellbook.com/ ({data['timestamp'][:10]}), made by src/get_combos.py\n")
        f.writelines(" | ".join(c) + "\n" for c in sorted(kept))
    print(len(data["variants"]), "listed,", len(kept), "kept")


def subsets(c):
    return [tuple(x for i, x in enumerate(c) if n >> i & 1) for n in range(1, 2 ** len(c) - 1)]


if __name__ == "__main__":
    main()
