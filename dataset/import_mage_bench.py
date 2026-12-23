"""Convert mage-bench's Commander games to engine/docs/decision-format.md.

    python3 dataset/import_mage_bench.py <mage-bench checkout> <output folder>

Only choices we can trust are kept; the summary counts what was left out and why.
"""
import collections, gzip, html, json, pathlib, re, sys

PHASES = {"PRECOMBAT_MAIN": "MAIN1", "POSTCOMBAT_MAIN": "MAIN2", "BEGIN_COMBAT": "COMBAT_BEGIN",
          "DECLARE_ATTACKERS": "COMBAT_DECLARE_ATTACKERS", "DECLARE_BLOCKERS": "COMBAT_DECLARE_BLOCKERS",
          "END_COMBAT": "COMBAT_END", "END_TURN": "END_OF_TURN"}
CHOOSE = {"GAME_TARGET": "target", "GAME_CHOOSE_ABILITY": "mode", "GAME_CHOOSE_CHOICE": "other",
          "GAME_CHOOSE_PILE": "other", "GAME_ASK": "may", "GAME_GET_AMOUNT": "amount"}
KINDS = {"land": "land", "cast": "spell", "activate": "ability"}


def load(path):
    # The files are JSON plus trailing commas (always at a line end, so strings are never touched)
    # and JSON5's extra string escapes.
    text = re.sub(r",(\s*\n\s*[}\]])", r"\1", path.read_text(encoding="utf-8"))
    extra = {"\n": "", "v": "\\u000b", "0": "\\u0000"}
    return json.loads(re.sub(r"\\(x[0-9a-fA-F]{2}|.|\n)", lambda m: m[0] if m[1] in '"\\/bfnrtu' else
                             "\\u00" + m[1][1:] if len(m[1]) == 3 else extra.get(m[1], m[1]), text))


def plain(text):
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    return re.sub(r"\s+", " ", re.sub(r"\[[0-9a-f]{3}\]", "", text)).strip()


def hand_of(snapshot, name):
    return next((sorted(c["name"] for c in p.get("hand") or []) for p in snapshot["players"] if p["name"] == name), None)


class Game:
    def __init__(self, raw):
        self.raw, self.snaps, self.cards = raw, raw["snapshots"], raw.get("card_data") or {}
        self.log = [(a["seq"], plain(a["message"])) for a in raw["actions"]]
        self.mistakes = {a["decision_index"]: a for a in raw.get("annotations") or [] if a.get("decision_index") is not None}
        self.skipped = collections.Counter()

    def card(self, c):
        name = c if isinstance(c, str) else c["name"]
        out = {"name": name}
        info = self.cards.get(name, {})
        kind = info.get("type_line") or (c.get("typeLine") if isinstance(c, dict) else None)
        if kind: out["type"] = kind
        if info.get("mana_cost"): out["cost"] = info["mana_cost"]
        if isinstance(c, dict):
            for k in ("tapped", "power", "toughness", "counters"):
                if c.get(k) not in (None, "", []): out[k] = c[k]
        return out

    def state(self, snap, seat):
        """The position as `seat` saw it: the snapshots show every hand, so the others become a size.
        Exile is left out because it can name face-down cards."""
        players, hand = [], []
        for p in snap["players"]:
            if p["name"] == seat: hand = [self.card(c) for c in p.get("hand") or []]
            players.append({"name": p["name"], "life": p["life"], "hand_size": p["hand_count"], "library_size": p["library_size"],
                            "lost": p.get("has_left", False), "battlefield": [self.card(c) for c in p["battlefield"]],
                            "graveyard": [self.card(c) for c in p["graveyard"]]})
        return {"turn": snap["turn"], "phase": PHASES.get(snap["step"], snap["step"]), "active": snap["active_player"],
                "stack": [self.card(c) for c in snap["stack"]], "hand": hand, "players": players}

    def option(self, c):
        """One `play` option, from either of the two shapes mage-bench has used."""
        out = {"id": c["index"] + 1}
        if "description" in c:
            text = c["description"]
            tag = re.search(r" \[(\w+)\]$", text)
            tag = tag.group(1) if tag else ""
            name = re.split(r" \[| \{| — ", text)[0]
            out.update(card=name, kind={"Land": "land", "Activate": "ability"}.get(tag, "spell"), text=text)
        else:
            out.update(card=c["name"], kind=KINDS.get(c.get("action"), "ability"))
            if c.get("playable_abilities"): out["text"] = " / ".join(c["playable_abilities"])
        return out

    def play(self, d, me):
        taken = d["action_result"].get("action_taken") or ""
        options = [self.option(c) for c in d["choices"]]
        if taken == "passed_priority": chosen = 0
        elif re.fullmatch(r"selected_\d+", taken): chosen = int(taken[9:]) + 1
        else: return None, "no clear answer"
        if d.get("cast_rolled_back"): return None, "play was undone"
        if chosen not in {0} | {o["id"] for o in options}: return None, "no clear answer"
        held = {c if isinstance(c, str) else c["name"] for zone in ("hand", "graveyard", "exile", "commanders") for c in me.get(zone) or []}
        if any(o["kind"] == "land" and o["card"] not in held for o in options):
            return None, "position does not match the options"
        row = {"decision": "play", "options": [{"id": 0, "kind": "pass", "text": "Pass"}] + options, "chosen": chosen}
        if any(o["card"].startswith("Unknown (") for o in options): row["options_complete"] = False
        return row, None

    def choose(self, d):
        kind, prompt = CHOOSE[d["action_type"]], plain(d["message"])
        taken, value = d["action_result"].get("action_taken") or "", None
        if kind == "may":
            options = [{"id": 1, "text": "Yes"}, {"id": 0, "text": "No"}]
            value = {"yes": 1, "no": 0}.get(taken)
        elif d["action_type"] == "GAME_CHOOSE_PILE":
            options = [{"id": 1, "text": "Pile 1"}, {"id": 2, "text": "Pile 2"}]
            value = d["chosen"]
        elif kind == "amount":
            options, value = [], (d["chosen_args"] or {}).get("amount")
        else:
            options = [{"id": c["index"], "text": plain(c.get("name") or c.get("description"))} for c in d["choices"]]
            for o, c in zip(options, d["choices"]):
                if c.get("controller"): o["controller"] = c["controller"]
            hit = re.fullmatch(r"selected_(?:target_|ability_|choice_)?(\d+)", taken)
            value = int(hit.group(1)) if hit else None
            if value not in [o["id"] for o in options]: value = None
        if value is None or isinstance(value, bool): return None, "no clear answer"
        return {"decision": "choose", "choose_kind": kind, "prompt": prompt, "options": options, "chosen": value}, None

    def combat_log(self, snap, active):
        """What the game log says about the next combat: [(attacker, defender, [blockers])], or None if unclear."""
        start = next((i for i, (seq, m) in enumerate(self.log) if seq > snap["seq"]
                      and re.match(re.escape(active) + r" (attacks .+ with \d+ creature|skip attack)", m)), None)
        turn = next((i for i, (seq, m) in enumerate(self.log) if seq > snap["seq"] and m.startswith("TURN ")), len(self.log))
        if start is None or start > turn: return None
        if self.log[start][1].endswith("skip attack"): return []
        hit = re.match(re.escape(active) + r" attacks (.+) with (\d+) creature", self.log[start][1])
        names = [p["name"] for p in snap["players"]]
        defender = hit.group(1) if hit.group(1) in names else None
        fights = []
        for _, m in self.log[start + 1:turn]:
            if m.startswith("Attacked player: "): defender = m[17:]
            line = re.match(r"Attacker: (.+?) \(-?\d+/-?\d+\) (unblocked|blocked by (.+))", m)
            if line and len(fights) < int(hit.group(2)):
                fights.append((line.group(1), defender, re.findall(r"(.+?) \(-?\d+/-?\d+\) ?", line.group(3) or "")))
        ok = len(fights) == int(hit.group(2)) and all(f[1] in names for f in fights)
        return fights if ok else None

    @staticmethod
    def pick(pool, name):
        found = next((c for c in pool if c["name"] == name), None)
        if found: pool.remove(found)
        return found

    def offered(self, d, kind):
        out = []
        for c in d["choices"]:
            if c.get("choice_type") != kind: continue
            if "name" in c: card = {k: c[k] for k in ("name", "power", "toughness") if k in c}
            else:
                hit = re.match(r"(.+) (-?\d+)/(-?\d+) \[", c["description"])
                card = dict(zip(("name", "power", "toughness"), hit.groups())) if hit else {"name": c["description"].split(" [")[0]}
            out.append({"id": len(out) + 1, **card})
        return out

    @staticmethod
    def tried(d):
        """The player picked creatures. If the log then shows none, the choice failed and says nothing about their intent."""
        return re.match(r"batch_|special_|selected_", d["action_result"].get("action_taken") or "")

    def attack(self, d, snap):
        attackers, fights = self.offered(d, "attacker"), self.combat_log(snap, d["player"])
        if not attackers or fights is None: return None, "combat unclear in the log"
        alive = [p["name"] for p in snap["players"] if p["name"] != d["player"] and not p.get("has_left")]
        defenders, pool, chosen = [{"id": i + 1, "name": n} for i, n in enumerate(alive)], list(attackers), {}
        for name, defender, _ in fights:
            card = self.pick(pool, name)
            if not card or defender not in alive: return None, "combat unclear in the log"
            chosen[str(card["id"])] = alive.index(defender) + 1
        if self.tried(d) and not chosen: return None, "combat unclear in the log"
        return {"decision": "attack", "attackers": attackers, "defenders": defenders, "chosen": chosen}, None

    def block(self, d, snap):
        blockers = self.offered(d, "blocker")
        fights = None
        for s in reversed(self.snaps[:d["snapshot_index"] + 1]):  # the log line comes before the blocks
            if s["turn"] != snap["turn"]: break
            if s["step"] in ("DECLARE_ATTACKERS", "PRECOMBAT_MAIN", "BEGIN_COMBAT"):
                fights = self.combat_log(s, snap["active_player"])
                break
        if not blockers or not fights: return None, "combat unclear in the log"
        attackers = [{"id": 101 + i, "name": n} for i, (n, who, _) in enumerate(fights) if who == d["player"]]
        ids, pool, chosen = {a["id"] for a in attackers}, list(blockers), {}
        for i, (_, who, by) in enumerate(fights):
            for name in by if 101 + i in ids else []:
                card = self.pick(pool, name)
                if not card: return None, "combat unclear in the log"
                chosen[str(card["id"])] = 101 + i
        if not attackers or self.tried(d) and not chosen: return None, "combat unclear in the log"
        return {"decision": "block", "attackers": attackers, "blockers": blockers, "chosen": chosen}, None

    def mulligan(self, d, snap, seen):
        # Every opening-hand question shares one snapshot, so only a seat's first question shows the right hand.
        if d["player"] in seen: return None, "mulligan hand unknown"
        seen.add(d["player"])
        taken = d["action_result"].get("action_taken")
        if taken not in ("yes", "no") or not hand_of(snap, d["player"]) or snap["turn"] > 1: return None, "mulligan hand unknown"
        later = self.snaps[d["snapshot_index"] + 1:]
        if taken == "no" and later:
            a, b = (collections.Counter(hand_of(s, d["player"])) for s in (snap, later[0]))
            if sum((a - b).values()) > 1: return None, "mulligan hand unknown"
        return {"decision": "mulligan", "chosen": taken == "no"}, None

    def convert(self, source_id):
        raw, rows, seen, combats = self.raw, [], set(), set()
        last = len(self.snaps) - 1
        frozen = sum(d["snapshot_index"] == last for d in raw["decisions"]) > 20  # position logging stopped early
        for d in raw["decisions"]:
            snap, msg = self.snaps[d["snapshot_index"]], d["message"]
            me = next(p for p in snap["players"] if p["name"] == d["player"])
            row, why = None, None
            if frozen and d["snapshot_index"] == last: why = "position missing"
            elif msg.startswith("Select a starting player"): why = "before the game"
            elif "ulligan" in msg and d["action_type"] == "GAME_ASK": row, why = self.mulligan(d, snap, seen)
            elif msg.startswith(("Select attackers", "Select blockers")):
                kind = "attack" if "attackers" in msg else "block"
                key = (kind, d["player"], snap["turn"], d["snapshot_index"])
                if key in combats or not self.offered(d, kind + "er"): why = "step of the same combat choice"
                else:
                    combats.add(key)
                    row, why = getattr(self, kind)(d, snap)
            elif "to attack" in msg and d["action_type"] == "GAME_TARGET" or msg.startswith("Select attacker to block"):
                why = "step of the same combat choice"
            elif d["action_type"] == "GAME_SELECT" and msg.startswith("Play "): row, why = self.play(d, me)
            elif d["action_type"] in CHOOSE: row, why = self.choose(d)
            else: why = "mana payment or empty"
            if not row:
                self.skipped[why] += 1
                continue
            row = {"type": "choice", "n": len(rows) + 1, "seat": d["player"], "source_index": d["index"],
                   "state": self.state(snap, d["player"]), **row}
            if d["index"] in self.mistakes: row["mistake"] = self.mistakes[d["index"]]["severity"]
            rows.append(row)
        first = {}
        for snap in self.snaps:
            for p in snap["players"]:
                if p.get("commanders"): first.setdefault(p["name"], p["commanders"])
        seats = []
        for p in raw["players"]:
            seat = {"name": p["name"], "player": p.get("model") or p["type"]}
            commander = first.get(p["name"]) or [p["commander"]] if p.get("commander") else first.get(p["name"])
            if commander: seat["commander"] = commander
            if p.get("deck_name"): seat["deck"] = p["deck_name"]
            seats.append(seat)
        game = {"type": "game", "v": 1, "id": "mage-bench-" + source_id, "source": "mage-bench", "format": "commander",
                "source_url": f"https://github.com/GregorStocks/mage-bench/blob/master/website/public/games/{source_id}.json5",
                "seats": seats, "winner": raw["winner"], "turns": raw["total_turns"], "finished": raw["winner"] is not None}
        return [game] + rows


def main(checkout, out):
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    kept, skipped, games = collections.Counter(), collections.Counter(), 0
    for path in sorted((pathlib.Path(checkout) / "website/public/games").glob("*.json5")):
        text = path.read_text(encoding="utf-8")
        if '"Commander Free For All"' not in text: continue
        game = Game(load(path))
        if len(game.raw["players"]) != 4: continue
        rows = game.convert(path.stem)
        with open(out / f"mage-bench-{path.stem}.jsonl.gz", "wb") as f, gzip.GzipFile("", "wb", mtime=0, fileobj=f) as z:
            z.write("".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in rows).encode())
        games += 1
        kept.update(r["decision"] for r in rows[1:])
        kept["flagged as mistakes"] += sum("mistake" in r for r in rows)
        skipped += game.skipped
    print(f"{games} games\nkept: {dict(kept)}\nleft out: {dict(skipped.most_common())}")


if __name__ == "__main__":
    main(*sys.argv[1:])
