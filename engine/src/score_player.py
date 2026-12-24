"""The score-based AI: gives every legal play points by the rules in scores.txt and takes the highest.

An outside player as the README describes, that the engine runs itself. It scores plays and responses, and leaves
mulligans, attacks and blocks to Forge. python3 score_player.py check  reads scores.txt and stops on a mistake.
"""
import functools, json, os, re, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 9100   # as in ais.json; only reachable inside the container
HOME = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILE = os.path.join(HOME, "scores.txt")
LISTS = os.path.join(os.environ.get("FORGE_HOME", "/opt/forge"), "res", "lists")   # Forge's own combo lists
RULES = """land land_new_color land_tapped land_bounces_itself ramp ramp_late draw draw_empty_hand draw_everyone make_tokens creature creature_power other_permanent
commander fits_plan mana_spent target_makes_mana target_land target_commander target_draws target_mana_value target_power
target_leader target_in_combo only_bounced wipe_theirs wipe_mine counter_mana_value counter_aimed_at_me counter_board_wipe
counter_commander counter_makes_mana counter_draws counter_combo counter_can_pay damage_player damage_wins keep_answer keep_mana
too_early pay_creature pay_mana_source used_again hits_me does_nothing combo_finishes combo_in_hand combo_one_away
combo_hold combo_go combo_step forge_agrees forge_objects forge_waits forge_warns
forge_other_target""".split()
WAITS = {"WaitForCombat", "WaitForMain2", "WaitForEndOfTurn", "AnotherTime"}
WARNS = {"WouldDestroyLegend", "WouldDestroyWorldEnchantment", "WouldBecomeZeroToughnessCreature", "IncreasesLifeInDanger", "BadEtbEffects"}
WIPES = ("DestroyAll", "DamageAll", "ChangeZoneAll", "SacrificeAll")
LANDS = re.compile(r"Land|Plains|Island|Swamp|Mountain|Forest")
FETCHES_LAND = re.compile(r"search your library for [^.]*\b(land|plains|island|swamp|mountain|forest)\b", re.I)
# What a commander's text asks for, and how to recognise a card that delivers it.
THEMES = [(re.compile(asks, re.I), re.compile(gives, re.I)) for asks, gives in (
    (r"\btokens?\b", r"\bcreate\b[^.]*\btokens?\b"),
    (r"\+1/\+1 counter", r"\+1/\+1 counter|proliferate"),
    (r"\bsacrifice|\bdies\b", r"\bsacrifice an?(other)? |\bdies\b"),
    (r"graveyard", r"graveyard|\bmill\b"),
    (r"\bartifacts?\b", r"^artifact|\bartifacts?\b"),
    (r"\benchantments?\b|\baura", r"^enchantment|\benchantments?\b"),
    (r"\bequip", r"equipment"),
    (r"instant (and|or) sorcery|noncreature spell", r"^(instant|sorcery)|instant (and|or) sorcery"),
    (r"gain(s|ed)? (\w+ )?life", r"gain(s|ed)? (\w+ )?life|lifelink"),
    (r"landfall|\blands?\b[^.]*\benters?\b", r"landfall|search your library for [^.]*\bland"),
    (r"draws? (a|your|their)[^.]*card", r"draws? (a|two|three|x|that many) cards?"))]


def read_scores(path=FILE):
    points, cards, known = {}, {}, set(RULES)
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            if not line.strip() or line.startswith("#"):
                continue
            try:
                name, value = [x.strip() for x in line.split("|")[:2]]
                if name.startswith("card "):
                    cards[name[5:].strip()] = float(value)
                    continue
                if name not in known or name in points:
                    raise ValueError(f"{name!r} is " + ("there twice" if name in points else "not a rule"))
                points[name] = float(value)
            except ValueError as e:
                raise SystemExit(f"scores.txt line {n}: {e}") from None
    if known - set(points):
        raise SystemExit("scores.txt lacks " + ", ".join(sorted(known - set(points))))
    return points, cards


@functools.cache
def combos():
    """Every known combo by card name. A combo is a set of slots, and a slot the names of which any one will do."""
    found = set()
    for name, first in ((os.path.join(HOME, "combos.txt"), 0), ("commander-bracket-combos.txt", 1), ("ai-commander-combos.txt", 1),
                        ("ai-combos.txt", 2)):
        try:
            with open(os.path.join(LISTS, name), encoding="utf-8") as f:
                for line in f:
                    parts = [x.strip() for x in line.split("#")[0].split("|")]
                    slots = [frozenset(n.strip() for n in x.split(" / ")) | {x.split(" // ")[0]} for x in parts[first:] if x]   # Forge names a card by its front
                    if len(slots) > 1:
                        found.add(frozenset(slots))
        except FileNotFoundError:
            print(f"combos: no {name} in {LISTS}", file=sys.stderr, flush=True)
    index = {}
    for combo in found:
        for name in frozenset().union(*combo):
            index.setdefault(name, []).append(combo)
    return index


def missing(name, have):
    """For each known combo with this card: the other slots that these cards don't fill."""
    for combo in combos().get(name, ()):
        yield combo, [s for s in combo if name not in s and not s & have]


def mana_value(cost):
    return sum(int(s) if s.isdigit() else s != "X" for s in re.findall(r"{([^}]+)}", cost or ""))


def number(x):
    return int(x) if re.fullmatch(r"\d+", str(x or "")) else None


class Table:
    """One question, with the lookups the rules need."""

    def __init__(self, q):
        s = q["state"]
        self.me, self.state, self.facts = q["seat"], s, q.get("cards", {})
        self.stack = {i["id"]: i for i in q.get("stack_items", [])}
        self.board, self.cards, self.known = {}, {}, {}
        for p in s["players"]:
            self.board[p["name"]] = p["battlefield"]
            for zone in ("graveyard", "command", "battlefield"):
                for c in p[zone]:
                    self.cards[c["id"]] = {**c, "controller": p["name"]}
            if p["name"] == self.me:
                self.commanders = [c for zone in ("command", "battlefield", "graveyard") for c in p[zone] if c.get("commander")]
        for c in s["hand"]:
            self.cards[c["id"]] = {**c, "controller": self.me}
        self.names = {n: {c["name"] for c in b} for n, b in self.board.items()}
        self.held = {c["name"] for c in s["hand"]} | {c["name"] for c in self.commanders}
        self.deck = set(q.get("deck", ())) | self.held | self.names[self.me]
        self.life = {p["name"]: p["life"] for p in s["players"]}
        rivals = {n: sum(mana_value(c.get("cost")) + c.get("power", 0) for c in b) for n, b in self.board.items() if n != self.me}
        self.leader = max(rivals, key=rivals.get) if any(rivals.values()) else None
        self.sources = [c for c in self.board[self.me] if self.mana(c)]
        asked = " ".join(c.get("cost", "") + self.fact(c).get("text", "") for c in self.commanders)
        self.identity = set(re.findall(r"[WUBRG](?=[^{]*})", asked)) or set("WUBRG")
        self.plan = " ".join(self.fact(c).get("text", "").replace(c["name"], "") for c in self.commanders)

    def fact(self, card):
        return self.facts.get(card.get("name"), {})

    def mana(self, card):
        return self.fact(card).get("mana") or ("any" if "Land" in card.get("type", "") else "")

    def colors(self, card):
        made = self.mana(card)
        named = set(re.findall(r"\b[WUBRG]\b", made))
        return self.identity & (named or (set("WUBRG") if "Any" in made or "Combo" in made else set()))

    def completes_combo(self, card, owner):
        key = card["name"], owner
        if key not in self.known:
            self.known[key] = any(not lacks for _, lacks in missing(card["name"], self.names[owner] - {card["name"]}))
        return self.known[key]

    def combo_rule(self, name, permanent):
        """How far playing this card brings a combo of my own deck."""
        table, best = self.names[self.me], None
        if name in table:
            return None
        for _, lacks in missing(name, table):
            if all(s & self.deck for s in lacks):
                short = sum(not s & self.held for s in lacks)
                rank = 0 if not lacks else 1 if not short else 2 if short == 1 else 3
                best = rank if best is None else min(best, rank)
        if best is None or best == 0 and not permanent:
            return None   # an instant that finishes a combo has its own right moment: Forge's opinion decides
        return ("combo_finishes", "combo_in_hand", "combo_one_away", None)[best] if permanent else "combo_hold"

    def fits_plan(self, card):
        kind, text = card.get("type", ""), self.fact(card).get("text", "")
        if card.get("commander") or not self.plan:
            return False
        if "Creature" in kind and " - " in kind:
            if any(re.search(rf"\b{re.escape(t)}s?\b", self.plan) for t in kind.split(" - ")[1].split()):
                return True
        return any(asks.search(self.plan) and gives.search(f"{kind}\n{text}") for asks, gives in THEMES)


def removes(effects):
    """The effect that takes its target off the table, unless it comes back."""
    if not effects or any(e["type"] == "DelayedTrigger" or e["type"] == "ChangeZone" and e.get("to") == "Battlefield"
                          and e.get("from") in ("Exile", "All") for e in effects[1:]):
        return None
    e = effects[0]
    gone = e["type"] in ("Destroy", "GainControl", "DealDamage") or (
        e["type"] == "ChangeZone" and "Battlefield" in e.get("from", "") and e.get("to") != "Battlefield")
    return e if gone else None


def target_rules(t, o, add):
    """Points for aiming a removal spell. False when these rules can't judge it."""
    e, target = removes(o.get("effects")), o.get("target")
    if not e or not target:
        return False
    if e["type"] == "DealDamage" and number(e.get("damage")) is None:
        return False
    if target["id"].startswith("player:"):
        if e["type"] != "DealDamage":
            return False
        if target["name"] == t.me:
            add("hits_me")
        else:
            add("damage_player", number(e["damage"]))
            add("damage_wins", t.life[target["name"]] <= number(e["damage"]))
        return True
    c = t.cards.get(int(target["id"].split(":")[1]))
    if c is None or e["type"] == "DealDamage" and "toughness" not in c:
        return False
    if c["controller"] == t.me:
        add("hits_me")
        return True
    fact = t.fact(c)
    if e["type"] == "DealDamage":
        add("does_nothing", number(e["damage"]) < c["toughness"])
    if e["type"] in ("Destroy", "DealDamage"):
        add("does_nothing", bool(re.search(r"^[^.:\"]*\bindestructible\b", fact.get("text", ""), re.I | re.M)))
    land = "Land" in c.get("type", "")
    add("target_land", land)
    add("target_makes_mana", not land and bool(fact.get("mana")))
    add("target_commander", c.get("commander", False))
    add("target_draws", "Draw" in fact.get("does", ()))
    add("target_mana_value", mana_value(c.get("cost")))
    add("target_power", max(0, c.get("power", 0)))
    add("target_leader", c["controller"] == t.leader)
    add("target_in_combo", t.completes_combo(c, c["controller"]))
    add("only_bounced", e.get("to") == "Hand")
    return True


def counter_rules(t, o, add):
    spell = t.stack.get((o.get("target") or {}).get("id"))
    if not spell or not o.get("effects") or o["effects"][0]["type"] != "Counter":
        return False
    if spell["controller"] == t.me:
        add("hits_me")
        return True
    does = {e["type"] for e in spell.get("effects", ())} | (set(t.fact(spell).get("does", ())) if spell["kind"] == "spell" else set())
    if spell["kind"] == "spell":
        add("counter_mana_value", mana_value(spell.get("cost")))
        add("counter_commander", spell.get("commander", False))
        add("counter_makes_mana", bool(t.fact(spell).get("mana")))
        add("counter_combo", not re.search(r"Instant|Sorcery", spell.get("type", "")) and t.completes_combo(spell, spell["controller"]))
    add("counter_aimed_at_me", any(x["name"] == t.me if x["id"].startswith("player:") else x.get("controller") == t.me for x in spell["targets"]))
    add("counter_board_wipe", bool(does & set(WIPES)))
    add("counter_draws", "Draw" in does)
    add("counter_can_pay", "unless" in o["effects"][0])
    return True


def wipe_rules(t, o, add):
    """A board wipe whose victims can be told from its text. False when they can't."""
    wipe = next((e for e in o.get("effects", ()) if e["type"] in WIPES), None)
    if not wipe or wipe["type"] == "DamageAll" or wipe["type"] == "ChangeZoneAll" and wipe.get("from") != "Battlefield":
        return False
    hit = {}
    for spec in wipe.get("affects", "").split(","):
        kind, _, limits = spec.partition(".")
        limits = set(filter(None, limits.split("+")))
        if kind not in ("Creature", "Artifact", "Enchantment", "Permanent") or limits - {"OppCtrl", "YouDontCtrl", "nonLand"}:
            return False
        for owner, cards in t.board.items():
            for c in cards:
                fits = kind == "Permanent" or kind in c.get("type", "")
                if fits and not ("nonLand" in limits and "Land" in c.get("type", "")) and not (owner == t.me and limits - {"nonLand"}):
                    hit[c["id"]] = owner
    mine = sum(x == t.me for x in hit.values())
    add("wipe_theirs", len(hit) - mine)
    add("wipe_mine", mine)
    return True


def score(t, o, points, cards):
    """The rules that apply to one option, as {rule: points}."""
    got = {}

    def add(rule, times=1):
        if times:
            got[rule] = got.get(rule, 0) + points[rule] * times

    card, forge = o.get("source") or t.cards.get(o["card_id"], {"name": o["card"]}), o.get("forge_would_play")
    fact, kind = t.fact(card), card.get("type", "")
    if o["card"] in cards:
        got["card"] = cards[o["card"]]
    if o.get("combo_step"):
        add("combo_step")
        return got
    if o["kind"] == "land":
        add("land")
        have = set().union(*map(t.colors, t.sources))
        add("land_new_color", len(t.colors(card) - have))
        add("land_tapped", bool(re.search(r"enters( the battlefield)? tapped\.", fact.get("text", ""))))
        add("land_bounces_itself", "return a land you control" in fact.get("text", "")
            and not any("Land" in c.get("type", "") for c in t.board[t.me]))
        combo = t.combo_rule(o["card"], True)
        add(combo or "combo_finishes", bool(combo))
        return got

    spell, cost = o["kind"] == "spell", mana_value(card.get("cost"))
    answer = target_rules(t, o, add) or counter_rules(t, o, add) or wipe_rules(t, o, add)
    if answer:
        add("keep_answer", spell)
        add("forge_agrees" if forge else "forge_other_target")
    else:
        says = o.get("forge_says")
        add("forge_agrees" if forge else "forge_waits" if says in WAITS and t.state["phase"] == "MAIN1"
            else "forge_warns" if says in WARNS else "forge_objects")
        effects = o.get("effects", ())
        permanent = spell and not re.search(r"Instant|Sorcery", kind)
        if permanent and fact.get("mana") or any(
                e["type"] == "ChangeZone" and "Library" in e.get("from", "") and e.get("to") == "Battlefield" and LANDS.search(e.get("affects", ""))
                for e in effects) or permanent and FETCHES_LAND.search(fact.get("text", "")):
            add("ramp")
            if len(t.sources) > 5 and points["ramp_late"]:
                got["ramp_late"] = max((len(t.sources) - 5) * points["ramp_late"], -points["ramp"])
        if any(e["type"] == "Draw" and "Opponent" not in e.get("who", "") for e in effects) or permanent and "Draw" in fact.get("does", ()):
            add("draw")
            add("draw_empty_hand", len(t.state["hand"]) <= 2)
            add("draw_everyone", not permanent and bool(re.search(r"each player draws", o.get("text", ""), re.I)))
        add("make_tokens", not permanent and any(e["type"] == "Token" and "Opponent" not in e.get("who", "") for e in effects))
        if permanent:
            add("creature" if "Creature" in kind else "other_permanent")
            add("creature_power", max(0, card.get("power", 0)))
            add("commander", card.get("commander", False))
        if spell:
            add("fits_plan", t.fits_plan(card))
            add("mana_spent", cost)
            combo = t.combo_rule(o["card"], permanent)
            add(combo or "combo_hold", bool(combo))
    mine, quiet = t.state["active"] == t.me, all(i["controller"] == t.me for i in t.stack.values())
    add("too_early", mine and quiet and t.state["phase"] in ("UPKEEP", "DRAW"))
    if spell and mine and quiet:
        free = sum(not c.get("tapped") for c in t.sources)
        held = [mana_value(c.get("cost")) for c in t.state["hand"] if c["id"] != o["card_id"] and "Counter" in t.fact(c).get("does", ())]
        add("keep_mana", any(free - cost < h <= free for h in held))
    if not spell:   # what stands before the colon is the price
        price = re.search(r"sacrifice (.+?)(,|$)", o.get("text", "").split(": ")[0], re.I)
        if price:
            itself = price[1].startswith(("this", card["name"]))
            add("pay_creature", not itself and bool(re.search(r"creature|goblin|token|permanent", price[1], re.I)))
            add("pay_mana_source", itself and "Land" not in kind and bool(fact.get("mana")) and "ramp" not in got)
        add("keep_answer", answer and bool(price))
    running = not spell and not answer and mine and not t.stack and t.state["phase"] in ("MAIN1", "MAIN2") \
        and o["card"] in t.names[t.me] and t.completes_combo(card, t.me) \
        and (o.get("target") or {}).get("name") != t.me
    add("combo_go" if running else "used_again", 1 if running else o.get("used_this_turn", 0))
    return got


def name_of(o):
    return o["card"] + (f" on {o['target']['name']}" if o.get("target") else "") if o["id"] else "passing"


def decide(q, points, cards):
    if q["decision"] != "play":
        return {"forge": True}
    t = Table(q)
    scores = {o["id"]: score(t, o, points, cards) if o["id"] else {} for o in q["options"]}
    total = {i: sum(s.values()) for i, s in scores.items()}
    order = sorted(q["options"], key=lambda o: (-total[o["id"]], o["id"]))
    best = order[0]
    # The same play at the same score would only repeat itself in the explanation.
    others = [o for n, o in enumerate(order[1:], 1) if name_of(o) not in {name_of(x) for x in order[:n]}][:2]
    parts = ", ".join(f"{r.replace('_', ' ')} {p:+g}" for r, p in scores[best["id"]].items())
    why = f"Scored {total[best['id']]:g} points ({parts}). " if parts else ""
    if others:
        why += "Next best: " + ", ".join(f"{name_of(o)} ({total[o['id']]:g})" for o in others) + "."
    return {"choice": best["id"], "why": why.strip(), "scores": {str(i): s for i, s in scores.items() if s}}


def serve():
    """Answers in the background, for the engine to call before it starts any game."""
    points, cards = read_scores()
    combos()   # read now, not during a game

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            raw = json.dumps(decide(json.loads(self.rfile.read(int(self.headers["Content-Length"]))), points, cards)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    if sys.argv[1:] == ["check"]:
        read_scores()
    else:
        serve()
        threading.Event().wait()
