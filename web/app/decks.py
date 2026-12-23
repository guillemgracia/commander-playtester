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


def snapshot_hash(cards):
    key = sorted((c["name"], c["qty"], bool(c["commander"])) for c in cards)
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()[:16]


def fetch_json(url, what, params=None):
    for attempt in range(3):
        try:
            r = httpx.get(url, params=params, timeout=30, follow_redirects=True,
                          headers={"User-Agent": "commander-playtester/1.0", "Accept": "application/json"})
        except httpx.HTTPError as e:
            if attempt == 2:
                raise DeckError(f"Could not reach {what}: {e}") from e
        else:
            if r.status_code == 200:
                try:
                    return r.json()
                except ValueError as e:
                    raise DeckError(f"{what} did not answer with JSON") from e
            if r.status_code in (403, 404):
                raise DeckError(f"{what} was not found, or it is private")
            if attempt == 2:
                raise DeckError(f"{what} answered with error {r.status_code}")
        time.sleep(2 * (attempt + 1))


# ---------- Archidekt

def archidekt_id(link):
    m = re.search(r"archidekt\.com/(?:api/)?decks/(\d+)", link) or re.fullmatch(r"\s*(\d+)\s*", link)
    return m.group(1) if m else None


def archidekt_list(username):
    """Public Commander decks of a user, as {id, updated}."""
    found, page = [], 1
    while page <= 40:
        data = fetch_json(f"{ARCHIDEKT}/v3/", "Your Archidekt deck list",
                          {"ownerUsername": username, "pageSize": 50, "page": page})
        for d in data.get("results", []):
            owner = (d.get("owner") or {}).get("username", "")
            # Archidekt ignores filters it does not know and then lists everyone's decks.
            if owner.lower() == username.lower() and d.get("deckFormat") == COMMANDER_FORMAT:
                found.append({"id": str(d["id"]), "updated": d.get("updatedAt")})
        if not data.get("next"):
            return found
        page += 1
        time.sleep(0.5)
    return found


def parse_archidekt(data):
    categories = {c["name"]: c for c in data.get("categories") or []}
    cards = []
    for row in data.get("cards") or []:
        if row.get("deletedAt"):
            continue
        names = row.get("categories") or []
        first = categories.get(names[0], {}) if names else {}
        if first.get("includedInDeck") is False:
            continue
        oracle = row["card"]["oracleCard"]
        types = oracle.get("types") or []
        cards.append({
            "name": oracle["name"],
            "qty": row.get("quantity", 1),
            "commander": bool(first.get("isPremier")) or bool(names and names[0] == "Commander"),
            "type": next((t for t in TYPES if t in types), "Other") if "Land" not in types else "Land",
            "colors": "".join(COLOR_LETTERS.get(c, "") for c in oracle.get("colorIdentity") or []),
            "layout": oracle.get("layout"),
            "uid": row["card"].get("uid"),
        })
    return finish({
        "source": "archidekt", "source_id": str(data["id"]), "name": data["name"],
        "owner": (data.get("owner") or {}).get("username"),
        "art": data.get("customFeatured") or data.get("featured") or None,
        "bracket": data.get("edhBracket"), "updated": data.get("updatedAt"),
    }, cards)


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


def edhrec_popular():
    """Slugs of popular commanders, used to draw random opponents."""
    data = fetch_json(f"{EDHREC}/commanders/year.json", "EDHREC's list of commanders")
    lists = data.get("container", {}).get("json_dict", {}).get("cardlists", [])
    slugs = [v["sanitized"] for cl in lists for v in cl.get("cardviews", []) if v.get("sanitized")]
    if not slugs:
        raise DeckError("EDHREC changed its list of commanders, so random opponents are unavailable")
    return slugs


def edhrec_deck(slug, bracket=None):
    path = f"{EDHREC}/average-decks/{slug}"
    if bracket in BRACKET_SLUGS:
        path += f"/{BRACKET_SLUGS[bracket]}"
    data = fetch_json(path + ".json", f"EDHREC's average deck for {slug}")
    return parse_edhrec(data, slug, bracket)


def parse_edhrec(data, slug, bracket):
    view = data.get("container", {}).get("json_dict", {}).get("card") or {}
    commanders = view.get("names") or ([view["name"]] if view.get("name") else [])
    lines = data.get("deck") or []
    if isinstance(lines, dict):
        lines = lines.get("cards") or []
    cards = []
    for line in lines:
        qty, card = CARD.match(str(line).strip()).groups()
        cards.append({"name": card, "qty": int(qty or 1), "commander": card in commanders,
                      "type": "Other", "colors": "", "layout": None, "uid": None})
    if not cards or not commanders:
        raise DeckError(f"EDHREC has no average deck for {slug}")
    if not any(c["commander"] for c in cards):
        cards = [{"name": n, "qty": 1, "commander": True, "type": "Other", "colors": "",
                  "layout": None, "uid": None} for n in commanders] + cards
    images = view.get("image_uris") or []
    art = images[0].get("art_crop") if images and isinstance(images[0], dict) else None
    return finish({"source": "edhrec", "source_id": f"{slug}/{bracket or 'any'}",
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
