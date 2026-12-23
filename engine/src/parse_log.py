"""Turn PodRunner logs into one JSON record per game.

Turn numbers: "turns" counts every player's turn, as Forge does. Per-seat figures use the seat's own turn
number (its 1st, 2nd, 3rd turn), which is what players mean by "cast on turn 4".
"""
import gzip, json, re, sys

SCREW_TURN, SCREW_LANDS = 5, 3      # screw: at most 3 lands in play after own turn 5
FLOOD_TURN, FLOOD_LANDS = 8, 8      # flood: 8+ lands in play when own turn 8 starts


def unescape(s):
    return re.sub(r"\\(.)", lambda m: "\n" if m.group(1) == "n" else m.group(1), s)


def parse(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        # split on "\n" only: card text may hold other characters that str.splitlines() breaks on
        rows = [[unescape(c) for c in line.split("\t")] for line in f.read().split("\n") if line]
    return parse_rows(rows)


def parse_rows(rows):
    if not rows or rows[0][0] != "META":
        raise ValueError("not a PodRunner log")
    _, pod, seed, status, winner, turns, wall, cpu = rows[0]
    seats, order = {}, []
    for r in rows:
        if r[0] == "SEAT":
            _, name, brain, deck, commander, size = r
            order.append(name)
            seats[name] = {"seat": len(order) - 1, "brain": brain, "deck": deck, "commander": commander,
                           "deck_size": int(size), "mulligans": 0, "commander_cast_turn": None,
                           "commander_casts": 0, "spells_cast": 0, "own_turns": 0, "eliminated_turn": None,
                           "eliminated_reason": None, "lands_by_turn_5": None, "mana_screw": None,
                           "mana_flood": None, "final_life": None, "final_hand": None}
        elif r[0] == "REMOTE":   # an outside player: how often it was asked, and how often Forge had to step in
            seats[r[1]].update(ai_decisions=int(r[2]), ai_fallbacks=int(r[3]), ai_problem=r[4] or None)
    owner = {}                       # game turn -> seat whose turn it is
    own = {n: 0 for n in seats}
    casts = {}
    for r in rows:
        kind, msg = r[0], r[1] if len(r) > 1 else ""
        if kind == "TURN":
            m = re.match(r"Turn (\d+) \((Seat\d)\)", msg)
            if m:
                owner[int(m.group(1))] = m.group(2)
                own[m.group(2)] += 1
        elif kind == "MULLIGAN":
            m = re.match(r"(Seat\d) has mulliganed", msg)
            if m:
                seats[m.group(1)]["mulligans"] += 1
        elif kind == "STACK_ADD":
            m = re.match(r"(Seat\d) cast (.+)", msg, re.S)
            if m:
                s = seats[m.group(1)]
                s["spells_cast"] += 1
                card = re.split(r" targeting ", m.group(2))[0].strip()
                casts.setdefault(m.group(1), []).append([own[m.group(1)], card])
                if any(card == c or card == c.split(" // ")[0] for c in [s["commander"], *s["commander"].split(" // ")]):
                    s["commander_casts"] += 1
                    if s["commander_cast_turn"] is None:
                        s["commander_cast_turn"] = own[m.group(1)]
        elif kind == "GAME_OUTCOME":
            m = re.match(r"(Seat\d) has lost because (.+)", msg)
            if m:
                seats[m.group(1)]["eliminated_reason"] = m.group(2)
    # Snapshots are taken as each turn begins and only list seats still in the game.
    count, last_seen, last_turn = {n: 0 for n in seats}, {}, 0
    for r in rows:
        if r[0] != "SNAP":
            continue
        turn, name, life, hand, lands = int(r[1]), r[2], int(r[3]), int(r[4]), int(r[5])
        s = seats[name]
        last_seen[name], last_turn = turn, max(last_turn, turn)
        s["final_life"], s["final_hand"] = life, hand
        if owner.get(turn) == name:
            count[name] += 1
            if count[name] == SCREW_TURN + 1:   # start of own turn 6: lands after turn 5 is complete
                s["lands_by_turn_5"] = lands
                s["mana_screw"] = lands <= SCREW_LANDS
            if count[name] == FLOOD_TURN:
                s["mana_flood"] = lands >= FLOOD_LANDS
    for n, s in seats.items():
        s["own_turns"] = own[n]
        if status == "ok" and n != winner and n in last_seen and s["eliminated_reason"]:
            s["eliminated_turn"] = last_seen[n]
        s["casts"] = casts.get(n, [])
    return {"id": pod, "seed": int(seed), "status": status, "timed_out": status == "timeout",
            "winner": seats[winner]["seat"] if winner else None, "turns": int(turns),
            "duration_s": round(int(wall) / 1000, 1), "cpu_s": round(int(cpu) / 1000, 1),
            "error": next((r[1] for r in rows if r[0] == "ERROR"), None),
            "seats": [seats[n] for n in order]}


if __name__ == "__main__":
    for p in sys.argv[1:]:
        print(json.dumps(parse(p), ensure_ascii=False))
