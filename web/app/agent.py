"""The deck advisor: one Claude chat per deck, with tools over the deck, the collection and the playtests."""
import json
import logging
import os
import threading
import time

import anthropic
from pydantic import BaseModel, Field, ValidationError

from . import decks as dk
from .stats import summarize

log = logging.getLogger("agent")

MODEL = os.environ.get("AGENT_MODEL", "claude-opus-5-6")
MODELS = {"claude-opus-5-6": "Opus 5.6, best advice", "claude-sonnet-5-6": "Sonnet 5.6, half the price", "claude-haiku-5-5": "Haiku 5.5, cheapest"}
MODELS.setdefault(MODEL, MODEL)
MAX_STEPS = 25
BETAS = ["server-side-fallback-2026-07-01", "thinking-binding-controls-2026-08-01"]

SYSTEM = """You help one person improve one of their Commander (EDH) decks inside their self-hosted playtesting app. \
This chat belongs to that deck.

What they want from the deck decides what a good change is: its theme, the feel of its games, the power level of their \
table, their budget, cards they love. Early in the chat, find out what you don't know yet with one or two short \
questions, and do useful analysis in the same reply. Afterwards respect what they told you, also when a stronger card exists.

Work from the tools, not from memory. View the deck before you comment on it, and look up any card whose text you are \
not sure about: new cards come out after your training. Prefer cards they own. When a card they own already sits in \
another deck they use, say so, since moving it weakens that deck. Name the price of cards they would have to buy.

Playtest numbers come from games that Forge's AI played. It plays combo and control poorly, and an even share of wins is \
25%. Look at the likely range before you draw conclusions, and say when there are too few games.

When you have concrete changes, record them with suggest_changes: the person sees them in a suggestions list next to the \
chat and applies them in Archidekt themselves. Pair each added card with a cut, so the deck stays at 100 cards. Don't \
repeat the full list in the chat; say in a few sentences what the changes do together. When they reject an idea, withdraw it.

Write short, plain replies in the language they write in. Use **bold** and "- " lists only where they help. Write card \
names as [[Card Name]], which the app turns into a preview."""


class NoInput(BaseModel):
    pass


class SearchCollection(BaseModel):
    text: str = Field("", description="Words that must all appear in the card's name, type line, rules text or tags, e.g. 'draw' or 'creature lifelink'")
    type: str = Field("", description="A word of the type line, e.g. Creature, Instant, Equipment, Elf")
    max_mana_value: float | None = None
    any_color: bool = Field(False, description="Also return cards outside the commander's color identity")
    limit: int = Field(40, ge=1, le=100)


class CardNames(BaseModel):
    names: list[str] = Field(min_length=1, max_length=45)


class SearchCards(BaseModel):
    query: str = Field(description="Scryfall syntax, e.g. 'id<=GU t:creature o:\"landfall\" mv<=3 eur<=5'")


class Change(BaseModel):
    add: str | None = Field(None, description="Exact name of the card to add")
    cut: str | None = Field(None, description="Exact name of the card to remove")
    reason: str = Field(description="One or two sentences for the person: why this helps this deck")


class SuggestChanges(BaseModel):
    changes: list[Change] = Field(min_length=1, max_length=30)


class SuggestionIds(BaseModel):
    ids: list[int] = Field(min_length=1)


TOOLS = {
    "view_deck": (NoInput, "The current deck list with categories, mana values, prices and the text of the commander, plus what is short or illegal."),
    "playtest_results": (NoInput, "Win rate and other statistics for each version of this deck, and how each opponent did against it."),
    "search_collection": (SearchCollection, "Search the cards the person owns. Says how many copies they own and which decks in use hold them."),
    "edhrec_recommendations": (NoInput, "Cards that other players put in decks with this commander, with how many are owned."),
    "look_up_cards": (CardNames, "Rules text, mana cost, price and number owned for cards by exact name."),
    "search_all_cards": (SearchCards, "Search every Magic card, owned or not. Returns one page."),
    "suggest_changes": (SuggestChanges, "Put changes in the person's suggestions list for this deck."),
    "list_suggestions": (NoInput, "All suggestions for this deck and whether the person accepted or dismissed them."),
    "withdraw_suggestions": (SuggestionIds, "Remove open suggestions from the list by id."),
}
DOING = {"view_deck": "Reading the deck", "playtest_results": "Checking playtests", "search_collection": "Searching your collection",
         "edhrec_recommendations": "Checking EDHREC", "look_up_cards": "Looking up cards", "search_all_cards": "Searching cards",
         "suggest_changes": "Writing suggestions", "list_suggestions": "Reading suggestions", "withdraw_suggestions": "Updating suggestions"}
TOOL_SPECS = [{"name": n, "description": d, "input_schema": m.model_json_schema(), "eager_input_streaming": True}
              for n, (m, d) in TOOLS.items()]


def owns(n):
    return "ownership unknown until the collection syncs" if n is None else f"owns {n}" if n else "not owned"


class ToolBox:
    def __init__(self, db, deck_id):
        self.db, self.deck_id = db, deck_id

    @property
    def deck(self):
        return self.db.one("SELECT * FROM decks WHERE id=?", self.deck_id)

    def cards(self):
        return self.db.cards(self.deck["snapshot"])

    def identity(self):
        colors = set()
        for c in self.cards():
            if c["commander"]:
                colors |= set(c["colors"] or (self.db.card(c["name"]) or {}).get("colors", ""))
        return colors

    def used_in(self):
        """Card name -> decks in real use, other than this one, that hold it."""
        out = {}
        for d in self.db.all("SELECT name, snapshot FROM decks WHERE kind='mine' AND archived=0 AND theorycrafted=0"
                             " AND id!=?", self.deck_id):
            for c in self.db.cards(d["snapshot"]):
                out.setdefault(c["name"].lower(), []).append(d["name"])
        return out

    def describe(self, info, used=None, text=True):
        bits = [info["name"], info["mana"] or "no mana cost", info["type_line"]]
        if info["power"]:
            bits.append(f"{info['power']}/{info['toughness']}")
        bits.append(f"{info['price']:.2f} EUR" if info["price"] else "price unknown")
        n = self.db.owned(info["name"])
        bits.append(owns(n))
        where = (used or {}).get(info["name"].lower())
        if n and where and info["name"] not in dk.BASICS.values():
            bits.append("in use in: " + ", ".join(where))
        if info["game_changer"]:
            bits.append("Game Changer")
        if not info["legal"]:
            bits.append("NOT LEGAL in Commander")
        line = " | ".join(bits)
        return line + "\n  " + info["text"].replace("\n", "\n  ") if text and info["text"] else line

    def know(self, names):
        """Facts for the names, asking Archidekt for the ones never seen before."""
        missing = [n for n in names if not self.db.card(n)]
        if missing:
            self.db.save_cards(dk.lookup_cards(missing))
        return {n: self.db.card(n) for n in names}

    def view_deck(self, _):
        d, cards = self.deck, self.cards()
        facts = self.know([c["name"] for c in cards])
        out = [f"Deck: {d['name']}", f"Bracket: {d['bracket'] or 'not set'} (Game Changers alone imply at least {dk.estimate_bracket(cards) or 'unknown'})",
               f"Theorycrafted: {'yes' if d['theorycrafted'] else 'no'}", f"Color identity: {''.join(sorted(self.identity())) or 'colorless'}",
               *("Problem: " + p for p in dk.problems(cards))]
        groups = {}
        for c in cards:
            groups.setdefault("Commander" if c["commander"] else c.get("category") or c["type"], []).append(c)
        for name, group in sorted(groups.items(), key=lambda g: (g[0] != "Commander", g[0])):
            out.append(f"\n{name} ({sum(c['qty'] for c in group)})")
            for c in group:
                i = facts[c["name"]]
                if not i:
                    out.append(f"{c['qty']} {c['name']} (unknown card)")
                elif c["commander"]:
                    out.append(self.describe(i))
                else:
                    out.append(f"{c['qty']} {c['name']} | {i['mana'] or 'no cost'} | {i['type_line']}"
                               + ("" if i["legal"] else " | NOT LEGAL in Commander"))
        return "\n".join(out)

    def playtest_results(self, _):
        out = []
        for v in self.db.all("SELECT * FROM deck_versions WHERE deck_id=? ORDER BY created DESC", self.deck_id):
            games = self.db.all("SELECT g.* FROM games g JOIN runs r ON r.id=g.run_id WHERE r.deck_id=? AND r.snapshot=?"
                                " AND g.status IN('done','failed')", self.deck_id, v["hash"])
            if not games:
                continue
            current = v["hash"] == self.deck["snapshot"]
            out.append(f"Card list from {time.strftime('%Y-%m-%d', time.localtime(v['created']))}{' (current)' if current else ''}: "
                       + json.dumps(summarize(games)))
            rivals = {}
            for g in games:
                r = json.loads(g["result"]) if g["result"] else None
                if not r or r.get("timed_out"):
                    continue
                for i, s in enumerate(json.loads(g["seats"])):
                    if i != g["hero"]:
                        rivals.setdefault(s["name"], [0, 0])[1] += 1
                        rivals[s["name"]][0] += r.get("winner") == i
            out += [f"  versus {n}: it won {w} of {t}" for n, (w, t) in sorted(rivals.items())]
        return "\n".join(out) or "No playtests of this deck yet. The person can start one in the Playtests tab."

    def search_collection(self, q):
        if not self.db.one("SELECT 1 FROM collection LIMIT 1"):
            return "The collection has not been synced yet."
        identity, used, words, hits = self.identity(), self.used_in(), q.text.lower().split(), []
        for row in self.db.all("SELECT c.info FROM collection o JOIN cards c ON c.name=o.name WHERE o.qty>0"):
            i = json.loads(row["info"])
            hay = " ".join([i["name"], i["type_line"], i["text"], *i["tags"]]).lower()
            if (all(w in hay for w in words) and q.type.lower() in i["type_line"].lower()
                    and (q.any_color or set(i["colors"]) <= identity)
                    and (q.max_mana_value is None or i["cmc"] <= q.max_mana_value)):
                hits.append(i)
        here = {c["name"] for c in self.cards()}
        hits = [i for i in hits if i["name"] not in here]
        hits.sort(key=lambda i: (i["cmc"], i["name"]))
        more = f"\n({len(hits) - q.limit} more matches: narrow the search)" if len(hits) > q.limit else ""
        return "\n".join(self.describe(i, used) for i in hits[:q.limit]) + more if hits else "No owned card matches, apart from ones already in the deck."

    def edhrec_recommendations(self, _):
        names = [c["name"].split(" // ")[0] for c in self.cards() if c["commander"]]
        here = {c["name"].split(" // ")[0].lower() for c in self.cards()}
        rows = [r for r in dk.edhrec_recommendations(dk.edhrec_slug(" ".join(names))) if r["name"].lower() not in here]
        rows.sort(key=lambda r: -(r["share"] or 0))
        if not rows:
            return "EDHREC has no recommendations for this commander."
        return "Not in the deck yet:\n" + "\n".join(
            f"{r['name']} | {r['list']} | synergy {r['synergy']} | in {round((r['share'] or 0) * 100)}% of decks | "
            + owns(self.db.owned(r["name"])) for r in rows[:150])

    def look_up_cards(self, q):
        used, facts = self.used_in(), self.know(q.names)
        return "\n".join(self.describe(i, used) if i else f"{n}: no card with that exact name" for n, i in facts.items())

    def search_all_cards(self, q):
        infos = dk.archidekt_search(q.query, 40)
        self.db.save_cards(infos)
        used = self.used_in()
        return "\n".join(self.describe(i, used) for i in infos) or "No card matches."

    def suggest_changes(self, q):
        cards = self.cards()
        here = {n: c for c in cards for n in (c["name"].lower(), c["name"].split(" // ")[0].lower())}
        facts, identity, out = self.know([c.add for c in q.changes if c.add]), self.identity(), []
        for c in q.changes:
            info, cut, bad = facts.get(c.add), here.get((c.cut or "").lower()), None
            if not c.add and not c.cut:
                bad = "name a card to add or to cut"
            elif c.add and not info:
                bad = f"there is no card named {c.add}"
            elif c.cut and not cut:
                bad = f"{c.cut} is not in the deck"
            elif info and not info["legal"]:
                bad = f"{info['name']} is not legal in Commander"
            elif info and not set(info["colors"]) <= identity:
                bad = f"{info['name']} is outside the commander's color identity"
            elif info and info["name"].lower() in here and "Basic" not in info["type_line"]:
                bad = f"{info['name']} is already in the deck"
            if bad:
                out.append(f"Not recorded: {bad}.")
                continue
            add, cut = info["name"] if info else None, cut["name"] if cut else None
            same = self.db.one("SELECT id FROM suggestions WHERE deck_id=? AND add_card IS ? AND cut_card IS ? AND status='open'",
                               self.deck_id, add, cut)
            if same:
                self.db.run("UPDATE suggestions SET reason=? WHERE id=?", c.reason, same["id"])
            sid = same["id"] if same else self.db.run(
                "INSERT INTO suggestions(deck_id,add_card,cut_card,reason,created) VALUES(?,?,?,?,?)",
                self.deck_id, add, cut, c.reason, time.time())
            out.append(f"Recorded as {sid}: add {add or 'nothing'}, cut {cut or 'nothing'}.")
        return "\n".join(out)

    def list_suggestions(self, _):
        rows = self.db.all("SELECT * FROM suggestions WHERE deck_id=? ORDER BY id", self.deck_id)
        return "\n".join(f"{s['id']} | {s['status']} | add {s['add_card'] or 'nothing'} | cut {s['cut_card'] or 'nothing'} | {s['reason']}"
                         for s in rows) or "No suggestions yet."

    def withdraw_suggestions(self, q):
        for i in q.ids:
            self.db.run("DELETE FROM suggestions WHERE id=? AND deck_id=? AND status='open'", i, self.deck_id)
        return "Done."

    def call(self, name, raw):
        """Returns (text, is_error)."""
        if name not in TOOLS:
            return f"There is no tool named {name}.", True
        try:
            return getattr(self, name)(TOOLS[name][0].model_validate(raw)), False
        except ValidationError as e:
            return "Invalid input: " + "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()), True
        except dk.DeckError as e:
            return str(e), True
        except Exception as e:
            log.exception("tool %s failed", name)
            return f"The tool failed: {e}", True


class Agent:
    def __init__(self, db, client=None):
        self.db, self.client = db, client
        self.live, self.lock = {}, threading.Lock()     # deck id -> state of the turn being written
        if client is None and (os.environ.get("ANTHROPIC_API_KEY") or "").strip():
            self.client = anthropic.Anthropic()

    def chat_no(self, deck_id):
        return self.db.get_setting(f"chat:{deck_id}", 1)

    @property
    def model(self):
        chosen = self.db.get_setting("agent_model", MODEL)
        return chosen if chosen in MODELS else MODEL

    def rows(self, deck_id):
        return self.db.all("SELECT role, content FROM messages WHERE deck_id=? AND chat=? ORDER BY id", deck_id, self.chat_no(deck_id))

    def save(self, deck_id, role, content):
        self.db.run("INSERT INTO messages(deck_id,chat,role,content,created) VALUES(?,?,?,?,?)",
                    deck_id, self.chat_no(deck_id), role, json.dumps(content), time.time())

    def view(self, deck_id):
        out = []
        for m in self.rows(deck_id):
            blocks = json.loads(m["content"])
            text = "\n\n".join(b["text"] for b in blocks if b["type"] == "text" and b["text"].strip())
            did = [DOING.get(b["name"], b["name"]) for b in blocks if b["type"] == "tool_use"]
            if text or did:
                out.append({"role": m["role"], "text": text, "did": did})
        live = self.live.get(deck_id) or {}
        return {"enabled": self.client is not None, "model": self.model, "models": MODELS, "messages": out, "busy": bool(live.get("busy")),
                "partial": live.get("text", ""), "doing": live.get("doing"), "error": live.get("error")}

    def send(self, deck_id, text):
        if self.client is None:
            raise dk.DeckError("Add an ANTHROPIC_API_KEY to the stack to use the chat")
        with self.lock:
            if (self.live.get(deck_id) or {}).get("busy"):
                raise dk.DeckError("Wait for the current answer, or stop it")
            self.live[deck_id] = state = {"busy": True, "text": "", "doing": "Thinking", "error": None, "stop": False}
        self.save(deck_id, "user", [{"type": "text", "text": text}])
        threading.Thread(target=self._turn, args=(deck_id, state), daemon=True).start()

    def stop(self, deck_id):
        if deck_id in self.live:
            self.live[deck_id]["stop"] = True

    def new_chat(self, deck_id):
        with self.lock:
            if (self.live.get(deck_id) or {}).get("busy"):
                raise dk.DeckError("Stop the current answer first")
            self.live.pop(deck_id, None)
            self.db.set_setting(f"chat:{deck_id}", self.chat_no(deck_id) + 1)

    def _turn(self, deck_id, state):
        try:
            self._loop(deck_id, state)
        except dk.DeckError as e:
            state["error"] = str(e)
        except anthropic.AuthenticationError:
            state["error"] = "Anthropic did not accept the API key"
        except anthropic.RateLimitError:
            state["error"] = "Anthropic's rate limit was reached. Try again in a minute"
        except anthropic.APIStatusError as e:
            state["error"] = f"Anthropic answered with an error: {e.message}"
        except anthropic.APIConnectionError:
            state["error"] = "Could not reach Anthropic"
        except Exception as e:
            log.exception("chat turn failed")
            state["error"] = f"Something went wrong: {e}"
        finally:
            state.update(busy=False, text="", doing=None)

    def _loop(self, deck_id, state):
        tools, bad_json, model = ToolBox(self.db, deck_id), 0, self.model
        # on a refusal Anthropic retries with another model; Haiku has no such fallback
        extra = {} if "haiku" in model else {"fallbacks": "default"}
        for _ in range(MAX_STEPS):
            state.update(text="", doing="Thinking")
            messages = [{"role": m["role"], "content": json.loads(m["content"])} for m in self.rows(deck_id)]
            try:
                with self.client.beta.messages.stream(
                        model=model, max_tokens=32000, system=SYSTEM, tools=TOOL_SPECS, messages=messages, betas=BETAS,
                        **extra, output_config={"effort": "medium"}, cache_control={"type": "ephemeral"},
                        # an update of this app may change the prompt or the tools under a stored chat
                        thinking={"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}}) as stream:
                    for event in stream:
                        if state["stop"]:
                            return
                        if event.type == "text":
                            state["text"] += event.text
                        elif event.type == "content_block_start" and event.content_block.type == "tool_use":
                            state["doing"] = DOING.get(event.content_block.name)
                    reply = stream.get_final_message()
            except ValueError:       # tool input that is not JSON at all
                bad_json += 1
                if bad_json > 2:
                    raise
                continue
            content = [b.model_dump(mode="json", exclude_unset=True) for b in reply.content]
            for b in content:
                b.pop("parsed_output", None)
            calls = [b for b in reply.content if b.type == "tool_use"]
            if reply.stop_reason == "tool_use":
                results = []
                for b in calls:
                    state["doing"] = DOING.get(b.name)
                    text, failed = tools.call(b.name, b.input)
                    results.append({"type": "tool_result", "tool_use_id": b.id, "content": text, "is_error": failed})
                with self.db.lock:     # a call and its result are stored together or not at all
                    self.save(deck_id, "assistant", content)
                    self.save(deck_id, "user", results)
                if state["stop"]:
                    return
            elif reply.stop_reason == "end_turn" and content:
                self.save(deck_id, "assistant", content)
                return
            elif reply.stop_reason == "refusal":
                raise dk.DeckError("Claude declined to answer that. Try to put it differently")
            else:
                raise dk.DeckError("The answer was cut off. Try again, or ask for less at once")
        raise dk.DeckError("This took too many steps. Ask for a smaller part")


