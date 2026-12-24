"""The deck advisor: one Claude chat per deck, with tools over the deck, the collection and the playtests.

It runs on Claude Code through the Agent SDK, so the owner can sign in with their own Claude plan or with an API key.
"""
import asyncio
import json
import logging
import os
import threading
import time
from datetime import datetime
from pathlib import Path

from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, ClaudeSDKError, RateLimitEvent, ResultMessage,
                              SdkMcpTool, StreamEvent, TextBlock, ToolUseBlock, create_sdk_mcp_server)
from pydantic import BaseModel, Field, ValidationError

from . import decks as dk
from .stats import summarize

log = logging.getLogger("agent")

MODEL = os.environ.get("AGENT_MODEL") or "claude-sonnet-5-6"
MODELS = {"claude-sonnet-5-6": "Sonnet 5.6, good and light", "claude-opus-5-6": "Opus 5.6, best advice, uses twice as much",
          "claude-haiku-5-5": "Haiku 5.5, lightest"}
MODELS.setdefault(MODEL, MODEL)
MAX_STEPS = 25
MCP = "mcp__app__"      # how Claude Code prefixes the names of our tools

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

def owns(db, name):
    n = db.owned(name)
    if not n:
        return "ownership unknown until the collection syncs" if n is None else "not owned"
    owners, me = db.owners(name), (db.get_setting("username") or "").lower()
    if [o["user"].lower() for o in owners] == [me]:
        return f"owns {n}"
    return "in the collections of " + ", ".join(f"{'the person' if o['user'].lower() == me else o['user']} ({o['qty']})" for o in owners)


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
        bits.append(owns(self.db, info["name"]))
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
        out = [f"Deck: {d['name']}", f"Bracket: {d['my_bracket'] or d['bracket'] or 'not set'} (Game Changers alone imply at least {dk.estimate_bracket(cards) or 'unknown'})",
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
            + owns(self.db, r["name"]) for r in rows[:150])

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


def credentials():
    """The owner's Claude plan if its token is set, else their API key, else None. Never both: Claude Code would prefer the key."""
    token, key = ((os.environ.get(n) or "").strip() for n in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY"))
    return {"CLAUDE_CODE_OAUTH_TOKEN": token, "ANTHROPIC_API_KEY": "" if token else key} if token or key else None


class Agent:
    def __init__(self, db, home):
        self.db, self.home, self.env = db, Path(home), credentials()
        self.live, self.lock = {}, threading.Lock()     # deck id -> state of the turn being written

    def chat_no(self, deck_id):
        return self.db.get_setting(f"chat:{deck_id}", 1)

    @property
    def model(self):
        chosen = self.db.get_setting("agent_model", MODEL)
        return chosen if chosen in MODELS else MODEL

    def rows(self, deck_id):
        """The chat as shown. Claude Code keeps its own full transcript under `home`."""
        return [(m["role"], json.loads(m["content"])) for m in self.db.all(
            "SELECT role, content FROM messages WHERE deck_id=? AND chat=? ORDER BY id", deck_id, self.chat_no(deck_id))]

    def save(self, deck_id, role, content):
        self.db.run("INSERT INTO messages(deck_id,chat,role,content,created) VALUES(?,?,?,?,?)",
                    deck_id, self.chat_no(deck_id), role, json.dumps(content), time.time())

    def usage(self):
        """How full the limits of the owner's plan are, as last reported by Claude. Empty with an API key."""
        if not self.env or not self.env["CLAUDE_CODE_OAUTH_TOKEN"]:
            return {}
        return {k: w for k, w in self.db.get_setting("plan_usage", {}).items() if (w.get("resetsAt") or 0) > time.time()}

    def view(self, deck_id):
        out = []
        for role, blocks in self.rows(deck_id):
            text = "\n\n".join(b["text"] for b in blocks if b["type"] == "text" and b["text"].strip())
            did = [DOING.get(b["name"], b["name"]) for b in blocks if b["type"] == "tool_use"]
            if text or did:
                out.append({"role": role, "text": text, "did": did})
        live = self.live.get(deck_id) or {}
        return {"enabled": self.env is not None, "model": self.model, "models": MODELS, "usage": self.usage(), "messages": out,
                "busy": bool(live.get("busy")), "partial": live.get("text", ""), "doing": live.get("doing"), "error": live.get("error")}

    def send(self, deck_id, text):
        if self.env is None:
            raise dk.DeckError("Add a CLAUDE_CODE_OAUTH_TOKEN or an ANTHROPIC_API_KEY to the stack to use the chat")
        with self.lock:
            if (self.live.get(deck_id) or {}).get("busy"):
                raise dk.DeckError("Wait for the current answer, or stop it")
            self.live[deck_id] = state = {"busy": True, "text": "", "doing": "Thinking", "error": None, "stop": False}
        earlier = self.rows(deck_id)
        self.save(deck_id, "user", [{"type": "text", "text": text}])
        threading.Thread(target=self._turn, args=(deck_id, text, earlier, state), daemon=True).start()

    def stop(self, deck_id):
        if deck_id in self.live:
            self.live[deck_id]["stop"] = True

    def new_chat(self, deck_id):
        with self.lock:
            if (self.live.get(deck_id) or {}).get("busy"):
                raise dk.DeckError("Stop the current answer first")
            self.live.pop(deck_id, None)
            self.db.set_setting(f"chat:{deck_id}", self.chat_no(deck_id) + 1)

    def _turn(self, deck_id, text, earlier, state):
        key = f"session:{deck_id}:{self.chat_no(deck_id)}"
        try:
            session = self.db.get_setting(key)
            if session and not any(self.home.glob(f"projects/*/{session}.jsonl")):
                session = None
            if not session and earlier:      # its transcript is gone: retell what was said
                said = "\n\n".join(f"{role}: {b['text']}" for role, blocks in earlier for b in blocks if b["type"] == "text")
                text = f"<earlier_chat>\n{said}\n</earlier_chat>\n\n{text}"
            asyncio.run(self._ask(deck_id, text, session, key, state))
        except dk.DeckError as e:
            state["error"] = str(e)
        except ClaudeSDKError as e:
            log.exception("Claude Code failed")
            if not state["stop"]:
                state["error"] = f"Claude Code stopped with an error: {e}"
        except Exception as e:
            log.exception("chat turn failed")
            state["error"] = f"Something went wrong: {e}"
        finally:
            state.update(busy=False, text="", doing=None)

    def _options(self, deck_id, session):
        box = ToolBox(self.db, deck_id)

        def handler(name):
            async def run(args):
                text, failed = await asyncio.to_thread(box.call, name, args)
                return {"content": [{"type": "text", "text": text}], "is_error": failed}
            return run
        tools = [SdkMcpTool(name=n, description=d, input_schema={"properties": {}, **m.model_json_schema()}, handler=handler(n))
                 for n, (m, d) in TOOLS.items()]
        work = self.home / "work"
        work.mkdir(parents=True, exist_ok=True)
        return ClaudeAgentOptions(
            # only the tools of this app: no shell, no files, no settings from the machine
            tools=[], mcp_servers={"app": create_sdk_mcp_server("app", tools=tools)}, allowed_tools=[MCP + "*"],
            strict_mcp_config=True, setting_sources=[], permission_mode="dontAsk", verbatim_prompts=True,
            settings=json.dumps({"cleanupPeriodDays": 3650}),
            system_prompt=SYSTEM, model=self.model, effort="medium", max_turns=MAX_STEPS, include_partial_messages=True,
            resume=session, cwd=work, stderr=lambda line: log.warning("claude: %s", line),
            env={**self.env, "CLAUDE_CONFIG_DIR": str(self.home), "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                 "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "ENABLE_TOOL_SEARCH": "false", "MAX_MCP_OUTPUT_TOKENS": "60000",
                 "CLAUDE_CODE_MAX_RETRIES": "3"})

    async def _ask(self, deck_id, text, session, key, state):
        async with ClaudeSDKClient(self._options(deck_id, session)) as client:
            async def watch_stop():
                while not state["stop"]:
                    await asyncio.sleep(.2)
                await client.interrupt()
            await client.query(text)
            watcher, problem = asyncio.create_task(watch_stop()), None
            try:
                async for m in client.receive_response():
                    if isinstance(m, StreamEvent):
                        e = m.event
                        if e["type"] == "message_start":
                            state.update(text="", doing="Thinking")
                        elif e["type"] == "content_block_delta" and e["delta"]["type"] == "text_delta":
                            state["text"] += e["delta"]["text"]
                        elif e["type"] == "content_block_start" and e["content_block"]["type"] == "tool_use":
                            state["doing"] = DOING.get(e["content_block"]["name"].removeprefix(MCP))
                    elif isinstance(m, RateLimitEvent):
                        if windows := m.rate_limit_info.raw.get("unifiedWindows"):
                            self.db.set_setting("plan_usage", {**self.db.get_setting("plan_usage", {}), **windows})
                        if m.rate_limit_info.status == "rejected":
                            problem = limit_reached(m.rate_limit_info.resets_at)
                    elif isinstance(m, AssistantMessage):
                        if m.error:
                            problem = problem or PROBLEMS.get(m.error)
                            continue
                        blocks = [{"type": "text", "text": b.text} if isinstance(b, TextBlock) else
                                  {"type": "tool_use", "name": b.name.removeprefix(MCP)}
                                  for b in m.content if isinstance(b, (TextBlock, ToolUseBlock))]
                        if blocks:
                            self.save(deck_id, "assistant", blocks)
                            state["text"] = ""
                    elif isinstance(m, ResultMessage):
                        self.db.set_setting(key, m.session_id)
                        if state["stop"]:
                            return
                        if m.subtype == "error_max_turns":
                            raise dk.DeckError("This took too many steps. Ask for a smaller part")
                        if m.stop_reason == "refusal":
                            raise dk.DeckError("Claude declined to answer that. Try to put it differently")
                        if m.is_error:
                            raise dk.DeckError(problem or m.result or "; ".join(m.errors or []) or "Claude could not answer")
            except ClaudeSDKError:
                if problem and not state["stop"]:
                    raise dk.DeckError(problem) from None
                raise
            finally:
                watcher.cancel()


PROBLEMS = {"authentication_failed": "Claude did not accept the sign-in. Create a new token with `claude setup-token`, or check the API key",
            "billing_error": "The Claude account has a billing problem or no credit left",
            "rate_limit": "Claude's usage limit was reached. Try again later",
            "server_error": "Claude is having trouble right now. Try again in a few minutes"}


def limit_reached(resets_at):
    when = f" It resets on {datetime.fromtimestamp(resets_at):%d %b at %H:%M}" if resets_at else ""
    return "Your Claude plan's limit is used up." + when
