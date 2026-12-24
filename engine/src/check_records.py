"""Check recorded games against docs/decision-format.md and summarise them: python3 check_records.py <file.jsonl.gz>..."""
import collections, gzip, json, sys

bad = 0
for path in sys.argv[1:]:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        rows = [json.loads(x) for x in f.read().split("\n") if x]
    game, choices, problems = rows[0], rows[1:], collections.Counter()
    names = {s["name"] for s in game["seats"]}
    kinds, real, sizes, unlisted, frame = collections.Counter(), 0, [], 0, 0
    if game.get("type") != "game" or game.get("v") != 1: problems["no v1 game line"] += 1
    if game.get("choices_lost"): problems["choices that could not be written"] = game["choices_lost"]
    if game.get("winner") not in names | {None}: problems["winner is not a seat"] += 1
    for c in choices:
        kinds[c["decision"]] += 1
        if c["seat"] not in names: problems["unknown seat"] += 1
        chosen = c.get("chosen")
        if c["decision"] == "play":
            ids = [o["id"] for o in c["options"]]
            sizes.append(len(ids))
            real += len(ids) > 1
            unlisted += any(o.get("unlisted") for o in c["options"])
            if chosen not in ids: problems["chosen play is not an option"] += 1
        elif c["decision"] in ("attack", "block"):
            real += 1
            own, key = ("attackers", "can_attack") if c["decision"] == "attack" else ("blockers", "can_block")
            legal = {str(x["id"]): x.get(key) for x in c.get(own, [])}   # None: the source doesn't say what was legal
            if any(k not in legal or (legal[k] is not None and v not in legal[k]) for k, v in chosen.items()): problems[f"illegal {c['decision']}"] += 1
        elif c["decision"] == "mulligan":
            real += 1
            if not isinstance(chosen, bool): problems["mulligan without true/false"] += 1
        elif c["decision"] == "choose":
            real += 1
            kinds["choose " + c["choose_kind"]] += 1
            ids = [o["id"] for o in c["options"]]
            picked = chosen if isinstance(chosen, list) else [chosen]
            if c["choose_kind"] not in ("amount", "name") and any(i not in ids for i in picked): problems["chosen thing is not an option"] += 1
            if isinstance(chosen, list) and not c.get("min", 0) <= len(chosen) <= c.get("max", len(ids)): problems["wrong number chosen"] += 1
            if "play" in c and not (c["play"] < c["n"] and choices[c["play"]]["decision"] == "play"): problems["play is not an earlier play"] += 1
        if c.get("frame", 0) < frame: problems["frames go back"] += 1
        frame = c.get("frame", frame)
    bad += bool(problems)
    print(f"{game['id']}: {len(choices)} choices {dict(kinds)}, {real} with a real alternative,"
          f" {sum(sizes) / max(1, len(sizes)):.1f} options per play, {unlisted} unlisted, winner {game['winner']}"
          + (f", PROBLEMS {dict(problems)}" if problems else ""))
sys.exit(bad > 0)
