"""How well does the rebuild work? Turns finished Forge games into lists of plays like those from videos, has Forge rebuild them,
and compares every turn with the real game.

  python3 check_rebuild.py prepare <folder with *.replay.jsonl.gz and *.jsonl.gz> <work folder>
  java ... PodRunner <work folder>/lines.tsv <work folder>/out <profiles> 300
  python3 check_rebuild.py compare <work folder>

Three kinds of list are made of each game: `full` tells what the video schema can hold, `patchy` lacks a third of the lands and one in ten
of the other plays, `casts` has nothing but the lands, spells and attacks, without a word on what came of them."""
import glob, gzip, json, os, random, re, statistics, sys
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "web"))
KINDS = ("full", "patchy", "casts", "nameless")


def lines(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return [json.loads(x) for x in f]


class Table:
    """A replay, played back frame by frame."""

    def __init__(self, path):
        self.head, *self.frames = lines(path)
        self.cards, self.zones, self.players = {}, {}, {}

    def __iter__(self):
        for f in self.frames:
            before = {k: list(v) for k, v in self.zones.items()}
            self.cards.update(f.get("cards") or {})
            self.zones.update(f.get("zones") or {})
            for k, v in (f.get("players") or {}).items():
                self.players.setdefault(k, {}).update(v)
            yield f, before

    def name(self, cid):
        c = self.cards.get(cid) or {"name": "?"}
        return c["name"] if not c.get("token") else c["name"].removesuffix(" Token") + " Token"


def where(zones):
    return {c["id"]: tuple(k.split("/")) for k, z in zones.items() if k != "stack" for c in z}


def video_game(path, kind, seed=1):
    """The game as someone would write it down from a video."""
    t, rnd = Table(path), random.Random(seed)
    record = lines(path.replace(".replay.jsonl.gz", ".jsonl.gz"))[0]
    seats, plays, open_play, out = t.head["seats"], [], None, []
    was, life = {}, {}
    for f, before in t:
        now = where(t.zones)
        moves = []
        for cid in set(now) | set(was):
            a, b = was.get(cid), now.get(cid)
            if a == b or not t.cards.get(cid): continue
            token = bool(t.cards[cid].get("token"))
            owner = next((c.get("owner") for z in t.zones.values() for c in z if c["id"] == cid and "owner" in c), None)
            whose = int((b or a)[0]) if owner is None else owner
            moves.append((cid, seats[whose], a[1] if a else "none" if token else "stack", b[1] if b else "none" if token else "stack", token,
                          seats[int(b[0])] if b and owner is not None else ""))
        who = f.get("seat")
        if f["kind"] == "cast" and f["focus"][0] not in was:      # a copy, which nobody would call a spell that was cast
            was = now
            continue
        if f["kind"] in ("land", "cast", "attack", "block") or f["kind"] == "ability" and " activates " in f["text"]:
            ids = f.get("focus") or []
            if f["kind"] == "ability":
                top = next((c for c in t.zones.get("stack") or [] if c["id"] in ids), None)
                ids = [top["source"]] if top else []
            if f["kind"] == "block":
                ids = [c["id"] for k, z in t.zones.items() if k.endswith("/battlefield") for c in z if c.get("blocking")]
                who = int(now[ids[0]][0]) if ids else who
            cards = [t.name(c) for c in ids]
            text = f["text"]
            stack = next((c for c in t.zones.get("stack") or [] if c["id"] in (f.get("focus") or [])), {})
            aims = [t.name(x) if x in t.cards else x for x in stack.get("targets") or []]
            if aims: text += " targeting " + " and ".join(aims)
            if f["kind"] == "ability": text += ": " + re.sub(r" \(\d+\)|\[.*?\]", "", stack.get("text", ""))
            if f["kind"] == "attack":
                at = {}
                for k, z in t.zones.items():
                    for c in z:
                        if "attacking" in c and c["id"] in ids: at.setdefault(c["attacking"], []).append(t.name(c["id"]))
                text = f"{seats[who]} attacks " + " and ".join(f"with {', '.join(n)} at {seats[d]}" for d, n in at.items())
                cards = [n for names in at.values() for n in names] or cards
            if f["kind"] == "block":
                got = {c["blocking"] for k, z in t.zones.items() for c in z if c.get("blocking")}
                text = f"{seats[who]} blocks {', '.join(t.name(x) for x in got)} with {', '.join(cards)}"
            open_play = {"turn": f["turn"], "seat": seats[who], "action": f["kind"], "cards": cards, "text": text, "sure": True, "changes": [], "life": []}
            if f["kind"] in ("land", "cast") and ids and was.get(ids[0]):
                start = was[ids[0]][1]
                brief = re.search(r"Instant|Sorcery", t.cards[ids[0]].get("type", ""))
                open_play["changes"].append({"seat": seats[who], "card": cards[0], "count": 1, "from": start, "to": "graveyard" if brief else "battlefield", "token": False, "controller": ""})
            open_play["_own"] = ids
            plays.append(open_play)
        for cid, _, a, b, *_ in moves:
            if a == "stack" and b == "graveyard":       # countered, or a brief spell that is through
                for p in reversed(plays[-6:]):
                    if cid in p["_own"] and p["action"] == "cast": p["changes"][0]["to"] = "graveyard"; break
        moves = [m for m in moves if not {m[2], m[3]} & {"stack"} and not (open_play and m[0] in open_play["_own"] and open_play["action"] in ("land", "cast"))]
        if open_play and open_play["turn"] != f["turn"]: open_play = None
        if open_play is None and f["kind"] == "resolve" and any({m[2], m[3]} != {"library", "hand"} for m in moves):     # something that happened by itself
            open_play = {"turn": f["turn"], "seat": seats[who], "action": "other", "cards": [], "text": f["text"], "sure": True, "changes": [], "life": [], "_own": []}
            plays.append(open_play)
        if open_play is not None and f["kind"] not in ("turn", "draw"):
            for cid, owner, a, b, token, side in moves:
                hidden = {a, b} <= {"library", "hand"}
                open_play["changes"].append({"seat": owner, "card": "" if hidden else t.name(cid), "count": 1, "from": a, "to": b, "token": token, "controller": side})
        for i, p in t.players.items():
            if p.get("lost") and int(i) not in [x[0] for x in out]: out.append((int(i), f["turn"]))
            if p.get("life") is not None and life.get(i) != p["life"]:
                if i in life and open_play is not None and f["kind"] not in ("turn", "draw") and rnd.random() < .5:
                    open_play["life"] = [x for x in open_play["life"] if x["seat"] != seats[int(i)]] + [{"seat": seats[int(i)], "life": p["life"]}]
                life[i] = p["life"]
        was = now
    if kind != "full":
        plays = [p for p in plays if rnd.random() > (1 / 3 if p["action"] == "land" else .1)] if kind == "patchy" else \
                [{**p, "changes": p["changes"][:1] if p["action"] in ("land", "cast") else [], "life": []} for p in plays if p["action"] in ("land", "cast", "attack")]
    for p in plays: p.pop("_own", None)
    if kind == "nameless":
        for p in plays:
            if p["action"] == "land" and rnd.random() < .5:
                p.update(cards=[], text=f"{p['seat']} plays a land.", changes=[{**p["changes"][0], "card": ""}] if p["changes"] else [])
    w = t.head.get("winner")
    decks = [{"player": s["name"], "commander": s["commander"], "bracket": None} for s in record["seats"]]
    game = {"tags": {"decks": decks}, "plays": plays, "winner": seats[w] if w is not None else None, "turns": t.head["turns"],
            "eliminated": [{"seat": seats[i], "turn": n} for i, n in out if i != w]}
    lists = {s["name"]: [{"name": c, "qty": 1, "commander": 1} for c in s["commander"]] + [{"name": n, "qty": q, "commander": 0} for n, q in s["decklist"].items()]
             for s in record["seats"]}
    types = {c["name"]: {"name": c["name"], "type_line": c.get("type", ""), "text": "", "cmc": 0, "colors": "", "legal": True} for c in t.cards.values()}
    return game, lists, types


def prepare(source, work):
    from app import rebuild
    os.makedirs(os.path.join(work, "out"), exist_ok=True)
    rows = []
    for path in sorted(glob.glob(os.path.join(source, "*.replay.jsonl.gz"))):
        for kind in KINDS:
            gid = os.path.basename(path).removesuffix(".replay.jsonl.gz") + "." + kind
            game, lists, types = video_game(path, kind)
            body = rebuild.plan(game, lists, types.get)
            for i, s in enumerate(body["seats"]):
                s["deck"] = f"{gid}.{i}.dck"
                with open(os.path.join(work, s["deck"]), "w") as f: f.write(s.pop("dck"))
            with open(os.path.join(work, gid + ".json"), "w") as f: json.dump({**body, "source": os.path.abspath(path), "game": game, "types": {n: c["type_line"] for n, c in types.items()}}, f)
            rows.append(f"REBUILD\t{gid}\t1\t{os.path.abspath(work)}/{gid}.json\t240\n")
    with open(os.path.join(work, "lines.tsv"), "w") as f: f.writelines(rows)
    print(len(rows), "lists")


def by_turn(path, order=None):
    """The table at the end of every turn: [(whose turn, {seat name: (life, battlefield, graveyard, exile)})]"""
    t, out, turn = Table(path), [], None
    names = order or t.head["seats"]

    def look():
        return {names[i]: (t.players.get(str(i), {}).get("life"), *(Counter(t.name(c["id"]) for c in t.zones.get(f"{i}/{z}") or []) for z in ("battlefield", "graveyard", "exile")))
                for i in range(len(names)) if not t.players.get(str(i), {}).get("lost")}
    for f in t.frames:
        if f["turn"] != turn:
            if turn: out.append((names[active], look()))
            turn = f["turn"]
        active = f.get("active", 0)
        t.cards.update(f.get("cards") or {})
        t.zones.update(f.get("zones") or {})
        for k, v in (f.get("players") or {}).items(): t.players.setdefault(k, {}).update(v)
    out.append((names[active], look()))
    return out


def align(real, made):
    """Pairs the turns by whose they are, with as few turns left over as possible: the rebuilt game may have one more or less."""
    a, b = [w for w, _ in real], [w for w, _ in made]
    cost = [[i + j for j in range(len(b) + 1)] for i in range(len(a) + 1)]
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            cost[i][j] = min(cost[i - 1][j] + 1, cost[i][j - 1] + 1, cost[i - 1][j - 1] if a[i - 1] == b[j - 1] else 10 ** 6)
    i, j, pairs = len(a), len(b), []
    while i and j:
        if a[i - 1] == b[j - 1] and cost[i][j] == cost[i - 1][j - 1]:
            i, j = i - 1, j - 1
            pairs.append((real[i][1], made[j][1]))
        elif cost[i][j] == cost[i - 1][j] + 1: i -= 1
        else: j -= 1
    return reversed(pairs)


def without_forge(script):
    """What the app shows of the same list by itself."""
    from app import matches
    order = [s["name"] for s in script["seats"]]
    shown = matches.from_plays(script["game"], script["types"])
    path = os.path.join(script["work"], "plain.jsonl.gz")
    with gzip.open(path, "wt", encoding="utf-8") as f:
        for x in ({k: v for k, v in shown.items() if k != "frames"}, *shown["frames"]): f.write(json.dumps(x) + "\n")
    return by_turn(path, shown["seats"])


def score(real, made, types):
    same = Counter()
    for a, b in align(real, made):
        for seat in a:
            if seat not in b: continue
            same["life"] += a[seat][0] == b[seat][0]
            same["seats"] += 1
            lands = [sum(k for n, k in x[seat][1].items() if "Land" in types.get(n, "")) for x in (a, b)]
            same["lands"] += abs(lands[0] - lands[1])
            a[seat], b[seat] = ((x[seat][0], Counter({n: k for n, k in x[seat][1].items() if "Land" not in types.get(n, "")}), *x[seat][2:]) for x in (a, b))
            for z, zone in enumerate(("battlefield", "graveyard"), 1):
                same[zone] += sum((a[seat][z] & b[seat][z]).values())
                same[zone + "_real"] += sum(a[seat][z].values())
                same[zone + "_made"] += sum(b[seat][z].values())
    return same


def compare(work):
    total = {k + x: Counter() for k in KINDS for x in ("", " without Forge")}
    for path in sorted(glob.glob(os.path.join(work, "*.json"))):
        gid = os.path.basename(path)[:-5]
        kind = gid.rsplit(".", 1)[1]
        with open(path) as f: script = json.load(f)
        report, replay = (os.path.join(work, "out", gid + x) for x in (".rebuild.json", ".replay.jsonl.gz"))
        if not os.path.exists(report):
            print(f"{gid}: not rebuilt")
            continue
        with open(report) as f: r = json.load(f)
        real, made = by_turn(script["source"]), by_turn(replay, [s["name"] for s in script["seats"]])
        same = score(real, made, script["types"])
        plain = score(real, without_forge({**script, "work": work}), script["types"])
        plain.update(games=1)
        total[kind + " without Forge"] += plain
        states = Counter(p["state"] for p in r["plays"])
        same.update({"plays": len(r["plays"]), "failed": states["failed"], "adjusted": states["adjusted"], "games": 1})
        total[kind] += same
        print(f"{gid:36} {r['status']:8} {show(same)} turns {len(real)}/{len(made)} {dict(states)} {r['guesses']} {r['corrections']}")
    for kind, same in total.items():
        if same: print(f"\n{kind}: {show(same)}, {same['games']} games", end="")
    print()


def show(s):
    def f1(z): return 2 * s[z] / max(1, s[z + "_real"] + s[z + "_made"])
    failed = f" failed {s['failed']}/{s['plays']}" if s["plays"] else ""
    return f"battlefield {f1('battlefield'):.0%} graveyard {f1('graveyard'):.0%} lands off by {s['lands'] / max(1, s['seats']):.1f} life right {s['life'] / max(1, s['seats']):.0%}{failed}"


if __name__ == "__main__":
    if sys.argv[1] == "prepare": prepare(*sys.argv[2:4])
    else: compare(sys.argv[2])
