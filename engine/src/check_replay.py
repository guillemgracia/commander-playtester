"""Play replays back and check them against docs/replay-format.md: python3 check_replay.py <file.replay.jsonl.gz>..."""
import collections, gzip, json, sys

KINDS = {"start", "turn", "draw", "land", "cast", "ability", "resolve", "attack", "block", "damage", "move", "end", "pass", "other"}
bad = 0
for path in sys.argv[1:]:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        head, *frames = [json.loads(x) for x in f.read().split("\n") if x]
    names, zones, kinds, problems, still = {}, {}, collections.Counter(), collections.Counter(), 0
    n = len(head["seats"])
    want = {f"{i}/{z}" for i in range(n) for z in ("hand", "library", "battlefield", "graveyard", "exile", "command")} | {"stack"}
    if set(frames[0].get("zones", {})) != want: problems["first frame is incomplete"] += 1
    for f in frames:
        kinds[f["kind"]] += 1
        if f["kind"] not in KINDS: problems["unknown kind"] += 1
        names.update(f.get("cards", {}))
        if "why" in f and not f["why"].get("text"): problems["reason without text"] += 1
        if set(f.get("zones", {})) - want: problems["unknown zone"] += 1
        zones.update(f.get("zones", {}))
        still += not f.get("zones") and not f.get("players")
        ids = [(c["id"], z) for z, cards in zones.items() for c in cards]
        if any(not i.startswith("a") and i not in names for i, _ in ids): problems["card without a name"] += 1
        twice = [i for i, k in collections.Counter(i for i, _ in ids).items() if k > 1]
        if twice: problems["card in two places"] += 1
    if frames[-1]["kind"] != "end": problems["no end"] += 1
    bad += bool(problems)
    print(f"{path.split('/')[-1]}: {len(frames)} frames, {head['turns']} turns, winner {head['winner']}, {still} without a change, {dict(kinds)}"
          + (f", PROBLEMS {dict(problems)}" if problems else ""))
sys.exit(bad > 0)
