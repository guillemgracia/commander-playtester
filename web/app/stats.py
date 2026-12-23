import json
import math


def wilson(wins, n, z=1.96):
    if not n:
        return None
    p = wins / n
    d = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [max(0.0, mid - half), min(1.0, mid + half)]


def mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def summarize(games):
    """Statistics for finished games, seen from the tested deck's seat."""
    done = [(g["hero"], json.loads(g["result"])) for g in games if g["status"] == "done"]
    played = [(hero, r) for hero, r in done if not r.get("timed_out")]
    n = len(played)
    wins = [r for hero, r in played if r.get("winner") == hero]

    def seat(field):
        out = []
        for hero, r in played:
            seats = r.get("seats") or []
            out.append(seats[hero].get(field) if hero < len(seats) else None)
        return out

    def rate(field):
        return mean([None if v is None else float(v) for v in seat(field)])

    return {
        "games": n,
        "wins": len(wins),
        "draws": sum(1 for _, r in played if r.get("winner") is None),
        "timed_out": len(done) - len(played),
        "failed": sum(1 for g in games if g["status"] == "failed"),
        "win_rate": len(wins) / n if n else None,
        "interval": wilson(len(wins), n),
        "win_turn": mean([r["seats"][r["winner"]].get("own_turns") for r in wins if r.get("seats")]),
        "commander_turn": mean(seat("commander_cast_turn")),
        "mulligans": mean(seat("mulligans")),
        "screw": rate("mana_screw"),
        "flood": rate("mana_flood"),
        "lands_t5": mean(seat("lands_by_turn_5")),
        "duration_s": mean([r.get("duration_s") for _, r in played]),
    }


def by_players(games):
    """The same games split by who played them, for decks tested with more than one AI."""
    groups = {}
    for g in games:
        groups.setdefault((g["ai"], g["opponent_ai"]), []).append(g)
    return [{"ai": a, "opponent_ai": o, **{k: s[k] for k in ("games", "wins", "win_rate", "interval")}}
            for (a, o), group in groups.items() if (s := summarize(group))["games"]]


def stand_ins(games):
    """Outside AIs that left more than a tenth of their decisions to Forge: {ai, share, problem}."""
    seen = {}
    for g in games:
        result = json.loads(g["result"]) if g["result"] else {}
        for i, seat in enumerate(result.get("seats") or []):
            if seat.get("ai_decisions"):
                t = seen.setdefault(g["ai"] if i == g["hero"] else g["opponent_ai"], [0, 0, None])
                t[0] += seat.get("ai_fallbacks") or 0
                t[1] += seat["ai_decisions"]
                t[2] = seat.get("ai_problem") or t[2]
    return [{"ai": a, "share": f / n, "problem": p} for a, (f, n, p) in seen.items() if f / n > 0.1]
