"""Deck importers (Archidekt, EDHREC, pasted text) and Forge deck export.

Every importer returns the same dict:
  source, source_id, name, owner, art, bracket, updated, hash, cards
where cards is a list of {name, qty, commander, type, colors, layout, uid}.
"""
import hashlib
import json
import re
import time
import unicodedata
from urllib.parse import unquote

import httpx

ARCHIDEKT = "https://archidekt.com/api/decks"
EDHREC = "https://json.edhrec.com/pages"
COMMANDER_FORMAT = 3
BRACKET_SLUGS = {1: "exhibition", 2: "core", 3: "upgraded", 4: "optimized", 5: "cedh"}
TYPES = ["Creature", "Planeswalker", "Battle", "Instant", "Sorcery", "Artifact", "Enchantment", "Land"]
COLOR_LETTERS = {"White": "W", "Blue": "U", "Black": "B", "Red": "R", "Green": "G"}
BASICS = {"W": "Plains", "U": "Island", "B": "Swamp", "R": "Mountain", "G": "Forest"}


class DeckError(Exception):
    """A problem the person can read and act on."""


class Missing(DeckError):
    """The other site answered, and it has no such thing."""


def snapshot_hash(cards):
    key = sorted((c["name"], c["qty"], bool(c["commander"])) for c in cards)
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()[:16]


def fetch_json(url, what, params=None, attempts=3):
    for attempt in range(attempts):
        pause = 2 * 2 ** attempt
        try:
            r = httpx.get(url, params=params, timeout=30, follow_redirects=True,
                          headers={"User-Agent": "commander-playtester/1.0", "Accept": "application/json"})
        except httpx.HTTPError as e:
            if attempt == attempts - 1:
                raise DeckError(f"Could not reach {what}: {e or type(e).__name__}") from e
        else:
            if r.status_code == 200:
                try:
                    return r.json()
                except ValueError as e:
                    raise DeckError(f"{what} did not answer with JSON") from e
            if r.status_code in (403, 404):
                raise Missing(f"{what} was not found, or it is private")
            if attempt == attempts - 1:
                raise DeckError(f"{what} answered with error {r.status_code}")
            if r.headers.get("retry-after", "").isdigit():
                pause = max(pause, min(int(r.headers["retry-after"]), 60))
        time.sleep(pause)


# ---------- Archidekt

def archidekt_id(link):
    m = re.search(r"archidekt\.com/(?:api/)?decks/(\d+)", link) or re.fullmatch(r"\s*(\d+)\s*", link)
    return m.group(1) if m else None


def archidekt_user(text):
    """The user a name or a profile, deck list or collection link stands for, as {id, name}."""
    text = text.strip()
    by_id = re.search(r"archidekt\.com/(?:api/)?(?:collection|user|users)/(?:v2/)?(\d+)", text)
    if by_id:
        data = fetch_json(f"https://archidekt.com/api/users/{by_id.group(1)}/", "That Archidekt user")
        return {"id": data["id"], "name": data["username"]}
    link = re.search(r"archidekt\.com/u/([^/?#]+)", text)
    name = unquote(link.group(1)) if link else text
    data = fetch_json("https://archidekt.com/api/users/", "The Archidekt user list", {"username": name})
    for u in data.get("results") or []:
        if u["username"].lower() == name.lower():
            return {"id": u["id"], "name": u["username"]}
    raise Missing(f"Archidekt has no user called {name}")


def archidekt_list(username):
    """Public Commander decks of a user, as {id, name, updated, theorycrafted}."""
    found, page = [], 1
    while page <= 40:
        data = fetch_json(f"{ARCHIDEKT}/v3/", f"The Archidekt deck list of {username}",
                          {"ownerUsername": username, "pageSize": 50, "page": page})
        for d in data.get("results", []):
            owner = (d.get("owner") or {}).get("username", "")
            # Archidekt ignores filters it does not know and then lists everyone's decks.
            if owner.lower() == username.lower() and d.get("deckFormat") == COMMANDER_FORMAT:
                found.append({"id": str(d["id"]), "name": d.get("name") or str(d["id"]), "owner_id": d["owner"].get("id"), "updated": d.get("updatedAt"),
                              "theorycrafted": bool(d.get("theorycrafted"))})
        if not data.get("next"):
            return found
        page += 1
        time.sleep(0.5)
    return found


def card_info(card):
    """The facts kept about a card, from an Archidekt card object."""
    o = card["oracleCard"]
    types = o.get("types") or []
    faces = o.get("faces") or []
    line = " ".join([*(o.get("superTypes") or []), *types])
    if o.get("subTypes"):
        line += " - " + " ".join(o["subTypes"])
    prices = card.get("prices") or {}
    return {
        "name": o["name"], "uid": card.get("uid"), "layout": o.get("layout"),
        "type": "Land" if "Land" in types else next((t for t in TYPES if t in types), "Other"),
        "type_line": line,
        "colors": "".join(COLOR_LETTERS.get(c, "") for c in o.get("colorIdentity") or []),
        "cmc": o.get("cmc") or 0,
        "mana": o.get("manaCost") or next((f["manaCost"] for f in faces if f.get("manaCost")), ""),
        "text": o.get("text") or "\n//\n".join(f.get("text") or "" for f in faces),
        "power": o.get("power") or None, "toughness": o.get("toughness") or None,
        "price": prices.get("cmMinimum") or prices.get("cm") or prices.get("cmfoil") or None,
        "game_changer": bool(o.get("gameChanger")),
        "legal": (o.get("legalities") or {}).get("commander") == "legal",
        "tags": (o.get("oTags") or [])[:25],
    }


IN_DECK = ("name", "uid", "layout", "type", "colors", "cmc", "mana", "price", "game_changer")


def parse_archidekt(data):
    categories = {c["name"]: c for c in data.get("categories") or []}
    cards, infos = [], []
    for row in data.get("cards") or []:
        if row.get("deletedAt"):
            continue
        names = row.get("categories") or []
        first = categories.get(names[0], {}) if names else {}
        if first.get("includedInDeck") is False:
            continue
        info = card_info(row["card"])
        infos.append(info)
        cards.append({
            **{k: info[k] for k in IN_DECK},
            "qty": row.get("quantity", 1),
            "commander": bool(first.get("isPremier")) or bool(names and names[0] == "Commander"),
            "category": names[0] if names else row["card"]["oracleCard"].get("defaultCategory") or info["type"],
        })
    deck = finish({
        "source": "archidekt", "source_id": str(data["id"]), "name": data["name"],
        "owner": (data.get("owner") or {}).get("username"),
        "art": data.get("customFeatured") or data.get("featured") or None,
        "bracket": data.get("edhBracket"), "updated": data.get("updatedAt"),
        "theorycrafted": bool(data.get("theorycrafted")),
    }, cards)
    deck["infos"] = infos
    return deck


def archidekt_search(query, limit=None):
    """Cards for a Scryfall-style query."""
    data = fetch_json("https://archidekt.com/api/cards/scryfall/", "Archidekt's card search",
                      {"search": query, "page": 1})
    return [card_info(c) for c in (data.get("results") or [])[:limit]]


def lookup_cards(names):
    """Facts for cards by exact name. Unknown names are simply missing from the answer."""
    found, names = [], [n.replace('"', "") for n in dict.fromkeys(names)]
    for i in range(0, len(names), 15):
        some = names[i:i + 15]
        found += archidekt_search(any_of(some))
        time.sleep(0.3)
        # The search leaves out cards from joke sets and other extras, such as Grimlock, Dinobot Leader, although people play them
        known = {f for c in found for f in faces(c["name"])}
        if left := [n for n in some if not known & set(faces(n))]:
            found += [c for c in archidekt_search(any_of(left) + " include:extras") if c["type"] != "Other" and "token" not in (c["layout"] or "").lower()
                      and "Token" not in c["type_line"] and any(set(faces(n)) & set(faces(c["name"])) for n in left)]
            time.sleep(0.3)
    return found


def any_of(names):
    return "(" + " or ".join(f'!"{n}"' for n in names) + ")"


def faces(name):
    """The names on a card, simplified so that spelling differences don't matter. Most cards have one."""
    return [re.sub(r"[^a-z0-9 ]", "", f.lower()) for f in name.split(" // ")]


def archidekt_collection(user_id, progress=lambda done, total: None):
    """Everything in a public collection: ({name: quantity}, card facts)."""
    owned, infos, page, seen = {}, {}, 1, 0
    while True:
        data = fetch_json(f"https://archidekt.com/api/collection/{user_id}/",
                          "The Archidekt collection", {"page": page}, attempts=6)
        rows = data.get("results") or []
        for row in rows:
            info = card_info(row["card"])
            owned[info["name"]] = owned.get(info["name"], 0) + (row.get("quantity") or 0)
            infos.setdefault(info["name"], info)
        seen += len(rows)
        progress(seen, data.get("count") or 0)
        if not data.get("next") or not rows:
            return owned, list(infos.values())
        page += 1
        time.sleep(0.3)


def archidekt_deck(deck_id):
    return parse_archidekt(fetch_json(f"{ARCHIDEKT}/{deck_id}/", f"Archidekt deck {deck_id}"))


# ---------- Pasted text

SECTION = re.compile(r"^\W*(commanders?|deck|main(?:board| deck)?|sideboard|maybeboard|considering|companion|"
                     r"about|name .*)\W*(?:\(\d+\))?:?$", re.I)
CARD = re.compile(r"^(?:(\d+)\s*x?\s+)?(.+?)$", re.I)


def parse_text(text, name, commander=""):
    cards, section = [], "deck"
    wanted = [c.strip().lower() for c in re.split(r"\s*\+\s*|\n", commander) if c.strip()]
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        head = SECTION.match(line)
        if head:
            section = head.group(1).lower()
            continue
        if section.startswith(("side", "maybe", "consider", "about", "name")):
            continue
        qty, card = CARD.match(line).groups()
        flagged = bool(re.search(r"\*CMDR\*|\[Commander[^\]]*\]", card, re.I))
        card = re.sub(r"\s*(\*[A-Z]+\*|\[[^\]]*\]|\^[^^]*\^|#.*$)", "", card)
        card = re.sub(r"\s+\([A-Za-z0-9]{2,6}\)(\s+\S+)?\s*$", "", card).strip()
        cards.append({"name": card, "qty": int(qty or 1),
                      "commander": flagged or section.startswith("commander") or card.lower() in wanted,
                      "type": "Other", "colors": "", "layout": None, "uid": None})
    for w in wanted:
        if not any(c["name"].lower() == w for c in cards):
            cards.insert(0, {"name": w.title() if commander.islower() else
                             next(c.strip() for c in re.split(r"\s*\+\s*|\n", commander) if c.strip().lower() == w),
                             "qty": 1, "commander": True, "type": "Other", "colors": "", "layout": None, "uid": None})
    if not cards:
        raise DeckError("That list has no cards in it")
    if not any(c["commander"] for c in cards):
        raise DeckError("Tell me the commander, so the deck can be played")
    deck = finish({"source": "text", "name": name, "owner": None, "art": None, "bracket": None, "updated": None}, cards)
    deck["source_id"] = re.sub(r"\W+", "-", name.lower()).strip("-") or deck["hash"]
    return deck


# ---------- EDHREC

def edhrec_slug(name):
    name = name.split(" // ")[0]
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", re.sub(r"['’,.!?\"]", "", name)).strip("-")


def edhrec_popular(pages=10):
    """Slugs of popular commanders, 100 a page, used to draw random opponents."""
    data = fetch_json(f"{EDHREC}/commanders/year.json", "EDHREC's list of commanders")
    lists = data.get("container", {}).get("json_dict", {}).get("cardlists", [])
    slugs = [v["sanitized"] for cl in lists for v in cl.get("cardviews", []) if v.get("sanitized")]
    if not slugs:
        raise DeckError("EDHREC changed its list of commanders, so random opponents are unavailable")
    more = next((cl["more"] for cl in lists if cl.get("more")), None)
    for _ in range(pages - 1):
        if not more:
            break
        try:
            data = fetch_json(f"{EDHREC}/{more}", "EDHREC's list of commanders")
        except DeckError:
            break       # the first page is enough to play
        slugs += [v["sanitized"] for v in data.get("cardviews") or [] if v.get("sanitized")]
        more = data.get("more")
    return list(dict.fromkeys(slugs))


def game_changers():
    """Names on the current Game Changers list."""
    names, page = set(), 1
    while page < 10:
        data = fetch_json("https://archidekt.com/api/cards/scryfall/", "Archidekt's card search",
                          {"search": "is:gamechanger", "page": page})
        names |= {c["oracleCard"]["name"] for c in data.get("results") or []}
        if not data.get("next"):
            break
        page += 1
    return names


def fits_bracket(deck, bracket, changers):
    """Whether an EDHREC average really stands for its bracket. EDHREC averages whatever people filed
    there: some low-bracket averages hold Game Changers, and some come from a handful of decks."""
    if bracket is None:
        return True
    if deck.get("samples") is not None and deck["samples"] < (30 if bracket == 1 else 100):
        return False
    allowed = 0 if bracket < 3 else 3 if bracket == 3 else 100
    return sum(c["name"] in changers for c in deck["cards"]) <= allowed


def edhrec_deck(slug, bracket=None):
    level = f"/{BRACKET_SLUGS[bracket]}" if bracket in BRACKET_SLUGS else ""
    what = f"EDHREC's average deck for {slug}"
    data = fetch_json(f"{EDHREC}/average-decks/{slug}{level}.json", what)
    moved = re.match(r"/average-decks/([a-z0-9-]+)", str(data.get("redirect") or ""))
    if moved:      # partners are filed under one order only
        slug = moved.group(1)
        data = fetch_json(f"{EDHREC}/average-decks/{slug}{level}.json", what)
    return parse_edhrec(data, slug, bracket)


def parse_edhrec(data, slug, bracket):
    view = data.get("container", {}).get("json_dict", {}).get("card") or {}
    deck = data.get("deck")
    if not isinstance(deck, dict) or not deck.get("commander") or not isinstance(deck.get("cards"), dict):
        raise Missing(f"EDHREC has no average deck for {slug}")
    commanders = deck["commander"]
    colors = "".join(c for c in view.get("color_identity") or [] if c in BASICS)

    def card(name, qty, kind, commander=False):
        return {"name": name, "qty": qty, "commander": commander, "type": kind if kind in TYPES else "Other",
                "colors": colors if commander else "", "layout": None, "uid": None}
    cards = [card(n, 1, "Creature", True) for n in commanders]
    cards += [card(n, qty, kind) for kind, rows in deck["cards"].items() for n, qty in rows if n not in commanders]
    images = view.get("image_uris") or []
    art = images[0].get("art_crop") if images and isinstance(images[0], dict) else None
    samples = (data.get("bracket_counts") or {}).get(str(bracket)) if bracket else None
    return finish({"source": "edhrec", "samples": samples, "source_id": f"{slug}/{bracket or 'any'}",
                   "name": " + ".join(commanders), "owner": "EDHREC average", "art": art,
                   "bracket": bracket, "updated": None}, cards)


# ---------- Shared

def finish(deck, cards):
    merged = {}
    for c in cards:
        key = (c["name"], c["commander"])
        if key in merged:
            merged[key]["qty"] += c["qty"]
        else:
            merged[key] = dict(c)
    deck["cards"] = list(merged.values())
    deck["hash"] = snapshot_hash(deck["cards"])
    return deck


def problems(cards):
    """Things that would stop a Commander game from starting."""
    out = []
    total = sum(c["qty"] for c in cards)
    commanders = sum(c["qty"] for c in cards if c["commander"])
    if total != 100:
        out.append(f"The deck has {total} cards instead of 100")
    if commanders not in (1, 2):
        out.append("The deck has no commander" if not commanders else f"The deck has {commanders} commanders")
    return out


def estimate_bracket(cards):
    """Lowest bracket the Game Changers rule allows. None when the source does not flag them."""
    if not any("game_changer" in c for c in cards):
        return None
    n = sum(c["qty"] for c in cards if c.get("game_changer"))
    return 2 if n == 0 else 3 if n <= 3 else 4


def forge_name(card):
    """Forge names split cards in full and every other two-faced card by its front."""
    if " // " in card["name"] and card.get("layout") not in ("split", "aftermath"):
        return card["name"].split(" // ")[0]
    return card["name"]


def to_dck(name, cards, renames=None):
    renames = renames or {}
    clean = re.sub(r"[^\w \-]", "", name).strip() or "Deck"

    def lines(commander):
        return [f"{c['qty']} {renames.get(forge_name(c), forge_name(c))}"
                for c in cards if bool(c["commander"]) == commander]
    return "\n".join(["[metadata]", f"Name={clean}", "[Commander]", *lines(True), "[Main]", *lines(False)]) + "\n"


def edhrec_recommendations(slug):
    """Cards EDHREC players put with a commander: {name, synergy, share, list}."""
    data = fetch_json(f"{EDHREC}/commanders/{slug}.json", f"EDHREC's page for {slug}")
    moved = re.match(r"/commanders/([a-z0-9-]+)", str(data.get("redirect") or ""))
    if moved:
        data = fetch_json(f"{EDHREC}/commanders/{moved.group(1)}.json", f"EDHREC's page for {slug}")
    out = {}
    for group in data.get("container", {}).get("json_dict", {}).get("cardlists") or []:
        for v in group.get("cardviews") or []:
            decks, possible = v.get("num_decks"), v.get("potential_decks")
            out.setdefault(v["name"], {"name": v["name"], "list": group.get("header"),
                                       "synergy": round(v["synergy"], 2) if v.get("synergy") is not None else None,
                                       "share": round(decks / possible, 2) if decks and possible else None})
    return list(out.values())
