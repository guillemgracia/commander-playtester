"""Finds cards the AI plays badly, from recorded games: python3 -I find_weak.py <folder with *.jsonl.gz and *.replay.jsonl.gz>

Two signs, for cards in hand and cast with the seat's own mana:
- passed over: the seat ended its main phase without casting it, though it could. Not counted for instants.
- no effect: an instant or sorcery resolved and nothing on the table changed.
These are suspects, not proof: some cards wait for good reasons (a board wipe), and some effects don't show on the
table (a card in the graveyard that may be cast again). Try a suspect in a deck with four copies before you call it
Weak in hints.txt.
"""
import collections, glob, gzip, json, os, sys


def read(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def from_choices(rows, cards):
    for o in rows:
        if o.get("decision") != "play":
            continue
        state = o["state"]
        if state["active"] != o["seat"] or state["stack"]:
            continue
        hand = {c["id"]: c for c in state["hand"]}
        for x in o["options"]:
            held = hand.get(x.get("card_id"))
            if not held or x["kind"] != "spell":
                continue
            c = cards[x["card"]]
            c["cast"] += x["id"] == o["chosen"]
            if state["phase"] == "MAIN2" and o["chosen"] == 0 and "Instant" not in held.get("type", ""):
                c["passed"] += 1


def from_replay(frames, cards):
    known, zones = {}, {}
    for f in frames:
        known.update(f.get("cards", {}))
        now = f.get("zones", {})
        card = (f.get("focus") or [None])[0]
        name, kind = (known.get(card, {}).get(k, "") for k in ("name", "type"))
        if f["kind"] == "resolve" and f["text"].startswith(name + " resolves") and ("Instant" in kind or "Sorcery" in kind):
            others = lambda table: [e for e in table if e["id"] != card]
            changed = f.get("players") or any(z != "stack" and others(zones.get(z, [])) != others(v) for z, v in now.items())
            cards[name]["resolved"] += 1
            cards[name]["no effect"] += not changed
        zones.update(now)


if __name__ == "__main__":
    cards = collections.defaultdict(collections.Counter)
    for path in sorted(glob.glob(os.path.join(sys.argv[1], "*.jsonl.gz"))):
        rows = read(path)
        if path.endswith(".replay.jsonl.gz"):
            from_replay(rows[1:], cards)
        else:
            from_choices(rows, cards)
    print("Passed over (at least 2 turns, and 4 times as often as cast):")
    for name, c in sorted(cards.items(), key=lambda e: -e[1]["passed"]):
        if c["passed"] >= max(2, 4 * c["cast"]):
            print(f"  {name}: {c['passed']} turns, cast {c['cast']}")
    print("Resolved without effect:")
    for name, c in sorted(cards.items(), key=lambda e: -e[1]["no effect"]):
        if c["no effect"]:
            print(f"  {name}: {c['no effect']} of {c['resolved']}")
