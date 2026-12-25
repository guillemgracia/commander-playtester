"""One way to ask any vendor's model for a JSON answer, with the vendor and model chosen per task in the settings.

Claude runs through Claude Code, so the owner's plan works. Every other vendor is reached through the chat completions API that OpenAI
started and the rest copied, which also covers programs on the person's own PC such as Ollama.

When the model that reads the transcripts reaches its limit, the next one of the person's list takes over until the limit renews.

With GATEWAY_URL none of that is used, except for Claude in the deck chat: the app asks the gateway for a purpose, such as "synthesis",
and the gateway decides which model answers and which one takes over. It is Bifrost, and the Home Network project keeps its stack.
"""
import asyncio
import json
import logging
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass, field

import httpx
import jsonschema
from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ClaudeSDKError, RateLimitEvent, ResultMessage, query
from fastapi import APIRouter
from pydantic import BaseModel, Field

from . import decks as dk, stack
from .agent import MODELS, PROBLEMS, credentials, limit_reached

log = logging.getLogger("llm")

# what the models are used for. A task without a choice of its own follows the first one
TASKS = {"videos": "Reads the transcripts", "rebuild": "Rebuilds the games that did not pass"}
CLAUDE = "claude"
VENDORS = {     # formats: how to ask for JSON, best first
    "openai": {"label": "OpenAI", "url": "https://api.openai.com/v1", "site": "https://platform.openai.com/api-keys", "env": "OPENAI_API_KEY",
               "cost": "Paid per use"},
    "gemini": {"label": "Google Gemini", "url": "https://generativelanguage.googleapis.com/v1beta/openai", "site": "https://aistudio.google.com/apikey",
               "env": "GEMINI_API_KEY", "cost": "Free every day up to a limit of each model. Paid if you turned billing on at Google"},
    "openrouter": {"label": "OpenRouter", "url": "https://openrouter.ai/api/v1", "site": "https://openrouter.ai/settings/keys", "env": "OPENROUTER_API_KEY",
                   "cost": "Paid per use, except the models that end in :free"},
    "deepseek": {"label": "DeepSeek", "url": "https://api.deepseek.com", "site": "https://platform.deepseek.com/api_keys", "env": "DEEPSEEK_API_KEY",
                 "formats": ("json_object", None), "cost": "Paid per use"},
    "mistral": {"label": "Mistral", "url": "https://api.mistral.ai/v1", "site": "https://console.mistral.ai/api-keys", "env": "MISTRAL_API_KEY",
                "cost": "Paid per use"},
    "custom": {"label": "Another service, or a model on your PC", "url": None, "site": None, "env": "CUSTOM_LLM_KEY",
               "cost": "Free on your own PC. Another service may charge"},
    "gateway": {"label": "The LLM gateway", "url": None, "site": None, "env": "GATEWAY_KEY", "cost": "The gateway decides which model answers, and what may cost money"},
}
GATEWAY = "gateway"
PACE = stack.number("LLM_TOKENS_MINUTE", 180_000, 1_000, 100_000_000)      # tokens a minute to send at most. Google's free limit is 250,000 for some models, and what the gateway tries again counts too
# After a limit a day. The gateway only passes on what its first model said when all of them fail, so another one may have been overloaded and work again
PROBE = 45 * 60
SHORT_WAITS = (65, 300)        # seconds to wait after the first and the second limit or overload in a row
PURPOSES = {"videos": "synthesis", "rebuild": "reconstruction"}      # what a task is called in the gateway
FORMER = "transcripts"         # what "synthesis" was called until 2026-12-25. A gateway may still have only that rule
CLAUDE_COST = "Counts toward your Claude plan. Paid per use with an API key"
# Who takes over while the person has no list of their own: only models of the vendor in use that Google gives for free, each with its own daily limit
NEXT = {"gemini": ["gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]}
FORMATS = ("json_schema", "json_object", None)
SECRETS = {"claude_token": "CLAUDE_CODE_OAUTH_TOKEN", "anthropic_key": "ANTHROPIC_API_KEY", **{f"{k}_key": v["env"] for k, v in VENDORS.items()}}
CLAUDE_KEYS = ("claude_token", "anthropic_key")
VARIABLES = {"vendor": "LLM_VENDOR", "model": "LLM_MODEL", "custom_url": "CUSTOM_LLM_URL", "next": "LLM_FALLBACK", "gateway": "GATEWAY_URL"}      # vendor and model are for the first task
ADDRESS = re.compile(r"https?://[^\s/]")
NOT_CHAT = re.compile(r"embed|whisper|tts|audio|realtime|transcri|speech|image|dall-e|sora|veo|imagen|moderation|ocr|rerank|lyria|aqa", re.I)
TOO_LONG = 1200     # seconds for one answer
SILENT = 300        # seconds without a word of the answer. A healthy model may think for minutes about a whole transcript before it begins


class Problem(Exception):
    """This one cannot be done, for a reason the person can act on."""


class Blocked(Problem):
    """Nothing can be done until something changes: a missing key, spent credits, a full Claude plan."""
    def __init__(self, text, until=None):
        super().__init__(text)
        self.until = until


class NoRule(Blocked):
    """The gateway doesn't know the name of this purpose."""


class Limit(Blocked):
    """The gateway's models are at their limit or overloaded. `daily` when it says so, `wait` is the time it asks for, in seconds."""
    def __init__(self, text, daily=False, wait=0):
        super().__init__(text)
        self.daily, self.wait = daily, wait


class Later(Blocked):
    """A model that stands in cannot do this one, so it waits for a better one. Others may go on."""


class Slow(Later):
    """The model didn't answer in time. Perhaps it does later."""
    def __init__(self, text):
        super().__init__(text, time.time() + 1800)


class Broken(Later):
    """The answer broke off, or the vendor failed while it answered. That says nothing about the game."""
    def __init__(self, text):
        super().__init__(text, time.time() + 600)


@dataclass
class Answer:
    data: dict
    model: str                                   # vendor and model, to keep with the result
    usage: dict = field(default_factory=dict)    # {"input", "output"} tokens, empty when the vendor doesn't say


class Choice(BaseModel):
    vendor: str
    model: str = Field(min_length=1, max_length=200)


class Settings(BaseModel):
    tasks: dict[str, Choice | None] = {}      # null: follow the first task
    next: list[Choice] | None = Field(None, max_length=10)      # who takes over at a limit, in this order. Only for the first task
    custom_url: str | None = Field(None, max_length=500)
    keys: dict[str, str] = {}      # empty removes one saved in the app, see stack.py


class LLM:
    def __init__(self, db, agent):
        self.db, self.agent = db, agent
        self.stack, self.given = stack.read(SECRETS), stack.read(VARIABLES)
        self.on_change = []      # called after the settings change
        self.resting = {}        # (vendor, model) -> (until, why)
        self.free_at = 0         # when the gateway may be asked again
        self.limits = {}         # purpose -> (how often in a row the gateway was at its limit or overloaded, since when, until when)
        self.using = {}          # thread -> the model that is answering it now
        self.pacing = threading.Lock()
        self.apply_claude()

    # ----- settings

    def secret(self, name):
        if name in CLAUDE_KEYS and any(self.stack[k] for k in CLAUDE_KEYS): return self.stack[name]      # one way to sign in, not half of each
        return self.stack[name] or stack.saved(self.db, name)

    def apply_claude(self):
        """The deck chat shares this Claude sign-in."""
        for name in CLAUDE_KEYS:
            os.environ[SECRETS[name]] = self.secret(name)
        self.agent.env = credentials()

    def choice(self, task):
        """(vendor, model) for a task."""
        if self.gateway(): return GATEWAY, PURPOSES.get(task, task)
        chosen, first = self.db.get_setting("llm", {}), next(iter(TASKS))
        c = chosen.get(task) or self.fixed() or chosen.get(first)
        if task == first: c = self.fixed() or c
        if c: return c["vendor"], c["model"]
        old = self.db.get_setting("videos", {}).get("model")      # from before other vendors were on offer
        return CLAUDE, old if old in MODELS else self.agent.model

    def gateway(self):
        """The address of the gateway, or "" when the app talks to the vendors itself."""
        url = self.given.get("gateway", "").rstrip("/")
        if not ADDRESS.match(url): return ""
        return url if "/" in url.split("://", 1)[1] else url + "/v1"

    def fixed(self):
        """The first task's choice, when the stack makes it."""
        vendor = self.given["vendor"].lower()
        if vendor != CLAUDE and vendor not in VENDORS or vendor != CLAUDE and not self.given["model"]: return None
        return {"vendor": vendor, "model": self.given["model"] or self.agent.model}

    def listed(self):
        """([choice], [problem]) from LLM_FALLBACK, written as vendor:model, vendor:model."""
        good, bad = [], []
        for text in stack.words(self.given["next"]):
            vendor, _, model = text.partition(":")
            vendor, model = vendor.strip().lower(), model.strip()
            if vendor == CLAUDE or vendor in VENDORS and model: good.append({"vendor": vendor, "model": model or self.agent.model})
            else: bad.append(f"LLM_FALLBACK: {text} is not used. Write it as vendor:model, with one of {', '.join([CLAUDE, *VENDORS])}")
        return good, bad

    def after(self):
        """The choices that take over from the first task's model, in order."""
        if self.gateway(): return []
        first = self.choice(next(iter(TASKS)))
        rows = self.listed()[0] or self.db.get_setting("llm_next")
        if rows is None: rows = [{"vendor": first[0], "model": m} for m in NEXT.get(first[0], [])]
        return [r for r in rows if (r["vendor"], r["model"]) != first]

    def chain(self, task):
        """The model of the task, and then those of the first one, which take over."""
        rows = self.after()
        return list(dict.fromkeys([self.choice(task), self.choice(next(iter(TASKS))), *((r["vendor"], r["model"]) for r in rows)]))

    def cost(self, vendor, model):
        """(whether it can cost money, in words)"""
        if vendor == "openrouter" and model.endswith(":free"): return False, "Free, up to a number of requests a day"
        return vendor not in ("gemini", "custom", GATEWAY) and not (vendor == CLAUDE and self.secret("claude_token")), CLAUDE_COST if vendor == CLAUDE else VENDORS[vendor]["cost"]

    def row(self, vendor, model):
        until, why = self.resting.get((vendor, model), (0, None))
        paid, cost = self.cost(vendor, model)
        return {"vendor": vendor, "model": model, "ready": self.ready(vendor), "paid": paid, "cost": cost, **({"until": until, "why": why} if until > time.time() else {"until": None, "why": None})}

    def problems(self):
        """What the stack gives and the app cannot use."""
        out, vendor, url = [], self.given["vendor"].lower(), self.given["custom_url"]
        if vendor and vendor != CLAUDE and vendor not in VENDORS: out.append(f"LLM_VENDOR is not used: it must be one of {', '.join([CLAUDE, *VENDORS])}")
        elif vendor and not self.fixed(): out.append("LLM_VENDOR is not used: LLM_MODEL is missing")
        elif self.given["model"] and not vendor: out.append("LLM_MODEL is not used: LLM_VENDOR is missing")
        if self.given.get("gateway") and not self.gateway(): out.append("GATEWAY_URL is not used: it must start with http:// or https://")
        if self.gateway() and not self.secret("gateway_key"): out.append("GATEWAY_KEY is missing: set it in Portainer to the key that the gateway has for this app")
        if url and not ADDRESS.match(url): out.append("CUSTOM_LLM_URL is not used: it must start with http:// or https://")
        return out + self.listed()[1]

    def own_url(self):
        url = self.given["custom_url"].rstrip("/")
        return url if ADDRESS.match(url) else ""

    def url(self, vendor):
        if vendor == GATEWAY: return self.gateway()
        return VENDORS[vendor]["url"] or self.own_url() or self.db.get_setting("llm_url", "")

    def ready(self, vendor):
        if vendor == CLAUDE: return self.agent.env is not None
        return bool(self.url(vendor)) and (vendor == "custom" or bool(self.secret(vendor + "_key")))

    def public(self):
        chosen = self.db.get_setting("llm", {})
        return {"tasks": [{"id": t, "label": label, "vendor": self.choice(t)[0], "model": self.choice(t)[1], "follows": i > 0 and t not in chosen,
                           "stack": VARIABLES["gateway"] if self.gateway() else "LLM_VENDOR and LLM_MODEL" if i == 0 and self.fixed() else None}
                          for i, (t, label) in enumerate(TASKS.items())],
                "first": self.row(*self.choice(next(iter(TASKS)))), "next": [self.row(r["vendor"], r["model"]) for r in self.after()],
                "next_stack": VARIABLES["next"] if self.listed()[0] else None,
                "vendors": [{"id": CLAUDE, "label": "Claude", "site": None, "ready": self.ready(CLAUDE), "cost": CLAUDE_COST},
                            *({"id": k, "label": v["label"], "site": v["site"], "ready": self.ready(k), "cost": v["cost"]} for k, v in VENDORS.items() if k != GATEWAY)],
                "gateway": self.gateway() or None, "custom_url": self.url("custom"), "custom_url_stack": VARIABLES["custom_url"] if self.own_url() else None,
                "problems": self.problems(), "secrets": stack.public(self.db, self.stack, SECRETS)}

    def configure(self, body):
        for task, c in [*body.tasks.items(), *((next(iter(TASKS)), c) for c in body.next or [])]:
            if task not in TASKS or c and c.vendor != CLAUDE and c.vendor not in VENDORS: raise dk.DeckError("The app does not know that AI")
        url = (body.custom_url or "").strip().rstrip("/")
        if url and not ADDRESS.match(url): raise dk.DeckError("The address must start with http:// or https://")
        stack.forget(self.db, body.keys, SECRETS)
        if body.custom_url is not None:
            self.db.set_setting("llm_url", url)
        if body.tasks:
            new = {**self.db.get_setting("llm", {}), **{t: c and c.model_dump() for t, c in body.tasks.items()}}
            self.db.set_setting("llm", {t: c for t, c in new.items() if c})
        if body.next is not None and not self.listed()[0]: self.db.set_setting("llm_next", [c.model_dump() for c in body.next])
        self.resting.clear()
        self.apply_claude()
        for f in self.on_change: f()

    def models(self, vendor):
        """[(id, label)] the vendor offers today."""
        if vendor == CLAUDE: return list(MODELS.items())
        if vendor not in VENDORS: raise dk.DeckError("The app does not know that AI")
        try:
            r = httpx.get(self.url(vendor) + "/models", headers=self._headers(vendor), timeout=30)
            if r.status_code != 200: raise _failure(vendor, r.status_code, r.text)
            rows = r.json()["data"]
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
            raise dk.DeckError(f"{self._who(vendor)} did not send its list of models: {e}") from e
        except (Problem, Unsupported) as e:
            raise dk.DeckError(str(e)) from e
        ids = sorted({m["id"].removeprefix("models/") for m in rows
                      if "supported_parameters" not in m or {"structured_outputs", "response_format"} & set(m["supported_parameters"] or [])})
        return [(i, i) for i in ids if not NOT_CHAT.search(i)]

    # ----- asking

    def ask(self, task, prompt, schema, system="", prefer=None):
        """An Answer whose data fits the JSON schema. Blocks for minutes, so never call it from a request.

        `prefer` is the model of an earlier Answer: it goes first if it can, so that one game is read by one model. A gateway chooses by itself.
        """
        if self.gateway(): return self._through_gateway(task, prompt, schema, system)
        chain, stuck, weak = self.chain(task), [], None
        if prefer: chain.sort(key=lambda c: _name(*c) != prefer)
        for vendor, model in chain:
            until, why = self.resting.get((vendor, model), (0, None))
            if time.time() < until:
                stuck.append(Blocked(why, until))
                continue
            self.using[threading.get_ident()] = who = _name(vendor, model)
            try: return self._ask(vendor, model, prompt, schema, system)
            except Blocked as e:
                stuck.append(e)
                if len(chain) == 1: raise
                if self.ready(vendor): self.resting[vendor, model] = (e.until or time.time() + 3600, str(e))
                log.warning("%s cannot be used now: %s", who, e)
            except Problem as e:      # of a model that stands in, it says nothing about the game
                if not stuck: raise
                weak = e
                log.warning("%s could not stand in: %s", who, e)
            finally: self.using.pop(threading.get_ident(), None)
        until = min((e.until or time.time() + 3600 for e in stuck if e.until or not weak), default=time.time() + 3600)
        if weak: raise Later(f"It waits for a better model, because the one that stood in failed: {weak}", until)
        raise Blocked("; ".join(dict.fromkeys(map(str, stuck))), until)

    def _through_gateway(self, task, prompt, schema, system):
        """Always asks for the purpose, because the gateway's rule with its stand-ins only applies to that name.
        A purpose without a rule of its own gets the one of "synthesis"."""
        me, began, first = threading.get_ident(), time.time(), PURPOSES[next(iter(TASKS))]
        self.using[me], purpose = "the LLM gateway", PURPOSES.get(task, task)
        try:
            for name in dict.fromkeys((purpose, first, FORMER)):
                try: answer = self._ask(GATEWAY, name, prompt, schema, system)
                except NoRule: log.info('the gateway has no rule for "%s"', name)
                else:
                    self.limits.pop(purpose, None)
                    log.info('"%s" was answered by %s after %.0f s', name, answer.model, time.time() - began)
                    return answer
            raise Blocked(f'The LLM gateway has no rule for "{first}". Add a routing rule with that name to it')
        except Limit as e:      # a limit a minute or an overload is often over soon. What is still there after two short waits takes longer
            with self.pacing:
                n, since, until = self.limits.get(purpose, (0, 0, 0))
                if began >= since or e.daily:       # requests that were on their way together meet the same limit, which counts once
                    until = time.time() + (min(e.wait or PROBE, PROBE) if e.daily else 3600 if n >= len(SHORT_WAITS) else max(SHORT_WAITS[n], e.wait))
                    self.limits[purpose] = (n + 1, time.time(), until)
            log.warning('"%s" is at a limit or overloaded, after %.0f s: %s', purpose, time.time() - began, e)
            out = Blocked(str(e), until)
            out.daily, out.renews = e.daily, time.time() + e.wait if e.daily and e.wait else None
            raise out from e
        except (Blocked, Problem) as e:
            log.warning('"%s" gave no answer after %.0f s: %s', purpose, time.time() - began, e)
            raise
        finally: self.using.pop(me, None)

    def _pace(self, gap):
        """Waits until the gateway may be asked again without running into a limit a minute, and books the time that this request uses up."""
        with self.pacing:
            wait = self.free_at - time.time()
            self.free_at = max(self.free_at, time.time()) + gap
        if wait > 0: time.sleep(wait)

    def _ask(self, vendor, model, prompt, schema, system):
        if not self.ready(vendor):
            raise Blocked("Reading needs your Claude account. Set CLAUDE_CODE_OAUTH_TOKEN in Portainer" if vendor == CLAUDE else f"Set {VENDORS[vendor]['env']} in Portainer"
                          if vendor != "custom" else "Add the address of your own AI service in the settings")
        if vendor == CLAUDE:
            data, usage = asyncio.run(self._claude(model, prompt, schema, system))
            by = None
        else:
            data, usage, by = self._other(vendor, model, prompt, schema, system)
        return Answer(data, by or _name(vendor, model), usage)

    async def _claude(self, model, prompt, schema, system):
        """Claude Code runs without any tool: it only reads and answers."""
        result, problem, resets = None, None, None
        with tempfile.TemporaryDirectory() as empty:
            options = ClaudeAgentOptions(
                tools=[], strict_mcp_config=True, setting_sources=[], permission_mode="dontAsk", verbatim_prompts=True, model=model,
                system_prompt=system or None, effort="medium", cwd=empty, output_format={"type": "json_schema", "schema": schema},
                stderr=lambda line: log.warning("claude: %s", line),
                env={**self.agent.env, "CLAUDE_CONFIG_DIR": str(self.agent.home), "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                     "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "ENABLE_TOOL_SEARCH": "false", "CLAUDE_CODE_MAX_RETRIES": "3",
                     "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "64000"})
            try:
                async with asyncio.timeout(TOO_LONG):
                    async for m in query(prompt=prompt, options=options):
                        if isinstance(m, RateLimitEvent) and m.rate_limit_info.status == "rejected":
                            problem, resets = limit_reached(m.rate_limit_info.resets_at), m.rate_limit_info.resets_at
                        elif isinstance(m, AssistantMessage) and m.error:
                            problem = problem or PROBLEMS.get(m.error)
                        elif isinstance(m, ResultMessage):
                            result = m
            except TimeoutError as e:
                raise Slow(f"Claude took more than {TOO_LONG // 60} minutes") from e
            except ClaudeSDKError as e:
                if not problem:
                    raise Problem(f"Claude Code stopped with an error: {e}") from e
        if problem and not (result and result.structured_output):
            raise Blocked(problem, resets)
        if result and result.stop_reason == "refusal":
            raise Problem("Claude declined to answer")
        if not result or result.is_error or not result.structured_output:
            raise Problem(f"Claude gave no usable answer: {(result and (result.result or result.subtype)) or 'no reply'}")
        u = result.usage or {}
        read = sum(u.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        return result.structured_output, {"input": read, "output": u.get("output_tokens") or 0} if u else {}

    def _who(self, vendor):
        return "Your own AI service" if vendor == "custom" else VENDORS[vendor]["label"]

    def _headers(self, vendor):
        key = self.secret(vendor + "_key")
        return {"Authorization": f"Bearer {key}"} if key else {}

    def _other(self, vendor, model, prompt, schema, system):
        """Asks for JSON in the strictest way the model takes, checks it, and lets the model correct itself once."""
        formats, usage = list(VENDORS[vendor].get("formats", FORMATS)), {}
        told = "Answer with one JSON object and nothing else. It must fit this JSON schema:\n" + json.dumps(schema, ensure_ascii=False)
        mistake = None
        for _ in range(2):
            while True:
                strict = formats[0] == "json_schema"
                text = prompt if strict else f"{prompt}\n\n{told}"
                if mistake: text += f"\n\nYour previous answer could not be used: {mistake}. Answer again, in full."
                body = {"model": model, "stream": True, "messages": [*([{"role": "system", "content": system}] if system else []), {"role": "user", "content": text}]}
                if strict: body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}}
                elif formats[0]: body["response_format"] = {"type": formats[0]}
                if vendor in ("openai", "gemini", "openrouter", "custom", GATEWAY): body["stream_options"] = {"include_usage": True}
                if vendor == "openrouter" and formats[0]: body["provider"] = {"require_parameters": True}
                spent = {}
                gap, read = _gap(len(text) / 4), True
                if vendor == GATEWAY: self._pace(gap)
                how, by = "failed", None
                try:
                    answer, spent, by = self._stream(vendor, body)
                    how = "answered"
                    break
                except (Slow, Broken):
                    how = "silent"
                    raise
                except Unsupported as e:
                    if len(formats) == 1: raise Problem(f"{self._who(vendor)} refused the request: {e}") from e
                    log.info("%s %s does not take %s: %s", vendor, model, formats[0], e)
                    formats.pop(0)
                except NoRule:
                    read = False
                    raise
                finally:
                    if read: self.tally(model if vendor == GATEWAY else vendor, by or ("" if vendor == GATEWAY else model), how)
                    if vendor == GATEWAY:
                        with self.pacing:
                            if not read: self.free_at -= gap
                            elif spent.get("input"): self.free_at += _gap(spent["input"]) - gap      # what it really took
                            else: self.free_at = max(self.free_at, time.time() + gap)                 # it may have been tried several times
            usage = {k: usage.get(k, 0) + v for k, v in spent.items()}
            if spent.get("input") and spent["input"] < len(text) / 12:
                raise Problem(f"{by or model} read only the beginning. Give it a longer context (in Ollama, set OLLAMA_CONTEXT_LENGTH) or choose another model")
            try:
                data = json.loads(_only_json(answer))
                jsonschema.validate(data, schema)
                return data, usage, by
            except ValueError:
                mistake = "it was not valid JSON"
            except jsonschema.ValidationError as e:
                mistake = f"{e.json_path}: {e.message[:300]}"
        raise Problem(f"{by or model} gave no usable answer, {mistake}. Try another model")

    def tally(self, rule, model, how):
        """Counts a request for its day, which ends when Google's free quota renews. Without an answer the gateway doesn't say which model it was."""
        day = int(renewal())
        self.db.run(f"INSERT INTO requests(day, rule, model, {how}) VALUES(?,?,?,1) ON CONFLICT(day, rule, model) DO UPDATE SET {how}={how}+1", day, rule, model)

    def tallied(self):
        """The counts of today and yesterday: [{"since", "rows"}], the newest first."""
        day = int(renewal())
        rows = self.db.all("SELECT * FROM requests WHERE day>? ORDER BY rule, answered DESC, model", day - 2 * 86400 - 7200)
        return [{"since": d - 86400 - 300, "rows": [r for r in rows if r["day"] == d]} for d in sorted({r["day"] for r in rows}, reverse=True)]

    def _stream(self, vendor, body):
        """(text, usage, the model that answered if a gateway chose it) of one request. Streamed, because a silent connection is cut long before a long answer is ready."""
        who, deadline = self._who(vendor), time.time() + TOO_LONG
        for attempt in range(4):
            parts, usage, end, by = [], {}, None, None
            try:
                with httpx.stream("POST", self.url(vendor) + "/chat/completions", json=body, headers=self._headers(vendor),
                                  timeout=httpx.Timeout(30, read=SILENT)) as r:
                    if r.status_code != 200:
                        r.read()
                        if vendor == GATEWAY: raise _gateway_failure(r.status_code, r.text, self.gateway(), body["model"])      # it has tried again already
                        wait, daily = _wait(r)
                        if r.status_code in (429, 500, 502, 503, 504, 529) and attempt < 3 and not daily:
                            time.sleep(min(wait + 1, 90) if wait is not None else 5 * 2 ** attempt)
                            continue
                        raise _failure(who, r.status_code, r.text)
                    if vendor == GATEWAY:
                        by = " ".join(filter(None, (r.headers.get(f"x-bifrost-routing-info-{x}") for x in ("provider", "model")))) or None
                        if "text/event-stream" not in r.headers.get("Content-Type", ""): raise _not_a_gateway(self.gateway())
                    heard = time.time()      # signs of life without content don't count
                    for line in r.iter_lines():
                        if time.time() > deadline: raise Slow(f"{who} took more than {TOO_LONG // 60} minutes")
                        if time.time() > heard + SILENT: raise Slow(f"{who} gave no answer for {SILENT // 60} minutes")
                        if not line.startswith("data:") or line[5:].strip() == "[DONE]": continue
                        chunk = json.loads(line[5:])
                        if chunk.get("error"): raise _stopped(who, chunk, vendor == GATEWAY)
                        if u := chunk.get("usage"): usage = {"input": u.get("prompt_tokens") or 0, "output": u.get("completion_tokens") or 0}
                        for c in chunk.get("choices") or []:
                            delta = c.get("delta") or {}
                            if delta.get("refusal"): raise Problem(f"{who} declined to answer")
                            if isinstance(delta.get("content"), str) and delta["content"]:
                                parts.append(delta["content"])
                                heard = time.time()
                            end = c.get("finish_reason") or end
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                if attempt == 3 and vendor == GATEWAY:
                    raise Blocked(f"The LLM gateway cannot be reached at {self.gateway()}. Check that it is running, and that GATEWAY_URL has the right address and port") from e
                if attempt == 3: raise Blocked(f"{who} cannot be reached: {e}") from e
                time.sleep(2 ** attempt)
                continue
            except httpx.ReadTimeout as e: raise Slow(f"{who} gave no answer for {SILENT // 60} minutes") from e
            except (httpx.HTTPError, json.JSONDecodeError) as e:
                raise Broken(f"The connection to {who} broke off: {e}") from e
            if end == "content_filter": raise Problem(f"{who} declined to answer")
            if end == "length": raise Problem(f"The answer was too long for {body['model']}. Choose a model with a larger output")
            return "".join(parts), usage, by


def _stopped(who, chunk, gateway):
    """The exception for an error in the middle of an answer. Only a few kinds are about the request; a lost connection or an overload is over some time later."""
    said = _message(chunk)
    if re.search(r"context.{0,20}(length|window)|too (long|many tokens)|maximum.{0,30}tokens|safety|content.?(filter|policy)|prohibited|declined", said, re.I):
        return Problem(f"{who} stopped with an error: {said}")
    if gateway and re.search(r"quota|rate.?limit|RESOURCE_EXHAUSTED|too many requests", json.dumps(chunk), re.I): return _gateway_failure(429, json.dumps(chunk), "", "")
    return Broken(f"{who} stopped with an error: {said}")


def _gap(tokens):
    """Seconds until the next request may follow one of this length."""
    return min(60, 60 * tokens / PACE)


def _name(vendor, model):
    """How a model is called in an Answer and in the records of the games."""
    return model if vendor == CLAUDE else f"{vendor} {model}"


def _wait(r):
    """(seconds the vendor asks to wait or None, whether a limit of the day is used up)"""
    text, after = r.text, r.headers.get("Retry-After", "")
    told = re.search(r'"retryDelay":\s*"([\d.]+)s"|retry in ([\d.]+)s\b', text)
    return int(after) if after.isdigit() else float(told[1] or told[2]) if told else None, r.status_code == 429 and bool(re.search("PerDay|per.day", text))


def _limit(who, text, said):
    """Blocked, with which limit it was and when it ends, as Google tells it."""
    ids, most, model = re.findall(r'"quotaId":\s*"([^"]+)"', text), re.search(r"limit: (\d+)", text), re.search(r"model: ([\w.-]+)", text)
    if not ids:
        ends = re.search(r'"X-RateLimit-Reset":\s*"?(\d{13})\b', text)      # OpenRouter, in milliseconds
        return Blocked(f"{who}'s limit was reached: {said}", int(ends[1]) / 1000 if ends else None)
    log.warning("%s limit: %s", who, text[:3000])
    daily = any("PerDay" in i for i in ids)
    kind = ("requests" if any("Request" in i for i in ids) else "tokens") + (" a day" if daily else " a minute")
    until = time.time() + 60
    if daily:      # they renew at midnight in California: 8:00 UTC, or 7:00 in summer
        until = renewal()
    return Blocked(f"{who}'s {'free ' if any('FreeTier' in i for i in ids) else ''}limit{f' of {most[1]}' if most else ''} {kind} is used up{f' for {model[1]}' if model else ''}", until)


def renewal():
    """When Google's daily limits renew: midnight in California, which is 8:00 UTC, or 7:00 in summer."""
    until = time.time() // 86400 * 86400 + 8 * 3600 + 300
    return until if until > time.time() else until + 86400


def _asked_wait(text):
    """The longest wait that an error asks for, in seconds, such as "retry in 17h50m3.2s"."""
    times = [sum(float(n or 0) * k for n, k in zip(m, (3600, 60, 1))) for m in re.findall(r"retry in (?:(\d+)h)?(?:(\d+)m(?!s))?(?:([\d.]+)s)?", text)]
    return max([0, *times, *(float(s) for s in re.findall(r'retryDelay\W+([\d.]+)s', text))])


class Unsupported(Exception):
    """The vendor didn't take the request as it was written."""


def _message(data):
    e = data.get("error", data) if isinstance(data, dict) else data
    return str(e.get("message") or e if isinstance(e, dict) else e)[:300]


def _failure(who, code, text):
    """The exception for an answer that isn't 200."""
    who = VENDORS[who]["label"] if who in VENDORS else who
    try:
        data = json.loads(text)
        said = _message(data[0] if isinstance(data, list) and data else data)
    except ValueError:
        said = text[:300]
    if code == 400 and re.search(r"api.?key", said, re.I) or code in (401, 403): return Blocked(f"{who} does not accept the key: {said}")
    if code == 402: return Blocked(f"{who} has no credit left: {said}")
    if code == 404: return Blocked(f"{who} does not have the model that is chosen in the settings: {said}")
    if code == 429: return _limit(who, text, said)
    if code == 413 or re.search(r"context.{0,20}(length|window)|too (long|many tokens)|maximum.{0,30}tokens", said, re.I): return Problem(f"This is too long for the model: {said}")
    if code in (400, 422): return Unsupported(said)
    return Problem(f"{who} answered with error {code}: {said}")


def _not_a_gateway(url):
    return Blocked(f"Something else than the LLM gateway answers at {url}. Check the address and port in GATEWAY_URL")


def _gateway_failure(code, text, url, name):
    """The exception for an answer of the gateway that isn't 200. It has asked every model it may by then, so the queue waits unless the game is at fault."""
    try: data = json.loads(text)
    except ValueError: data = None
    if not isinstance(data, dict) or "error" not in data: return Blocked(f"The LLM gateway is not ready, or something in front of it failed (error {code})") if code in (502, 503, 504) else _not_a_gateway(url)
    said, kind = _message(data), str(data.get("type"))
    if code == 401: return Blocked("The LLM gateway does not accept the key. GATEWAY_KEY must be the key that the gateway has for this app")
    if code == 403: return Blocked(f"The LLM gateway does not allow this app to use the model: {said}")
    if code == 402: return Blocked(f"The models of the LLM gateway have no credit left: {said}")
    if code == 429:
        # the gateway's own retry_after_ms may be minutes for a limit a day, so what the vendor wrote counts more
        after, asked = (data.get("extra_fields") or {}).get("retry_after_ms") or 0, _asked_wait(text)
        google, daily = re.search(r"free_tier|generativelanguage|RESOURCE_EXHAUSTED|PerDay", text), asked > 3600 or re.search(r"per.?day|daily", text, re.I)
        if daily and google:
            most, model = re.search(r"limit: (\d+)", text), re.search(r"model: ([\w.-]+)", text)
            return Limit("Google's free quota is used up" + (f" ({most[1]} requests a day{f' for {model[1]}' if model else ' per model'})" if most else ""), True, asked + 60 if asked > 3600 else renewal() - time.time())
        if daily: return Limit(f"The models of the LLM gateway have reached their limit: {said.splitlines()[0]}", True, asked)
        return Limit(f"The models of the LLM gateway have reached their limit: {said.splitlines()[0]}", False, max(after / 1000, asked))
    if kind == "upstream_credentials_exhausted": return Blocked(f"A key inside the LLM gateway is not accepted or has no credit left: {said}")
    if "auto resolve a provider" in said: return NoRule(f'The LLM gateway has no rule for "{name}". Add a routing rule with that name to it')
    if kind == "no_key_supports_model" or "no keys found" in said or "config for provider" in said or code == 404: return Blocked(f"The LLM gateway does not have the model of its rule: {said}")
    if code >= 500: return Limit(f"The LLM gateway got no answer from its models: {said}")
    return _failure("The LLM gateway", code, text)


def _only_json(text):
    """The object in an answer that may come with thoughts or a code fence around it."""
    text = re.sub(r"^\s*<think>.*?</think>", "", text, flags=re.S)
    return text[text.find("{"):text.rfind("}") + 1]


def routes(llm):
    router = APIRouter(prefix="/api/llm")

    @router.get("")
    def view():
        return llm.public()

    @router.put("")
    def configure(body: Settings):
        llm.configure(body)
        return llm.public()

    @router.get("/{vendor}/models")
    def models(vendor: str):
        if not llm.ready(vendor) and vendor != CLAUDE: raise dk.DeckError("Save its key first, then its models are listed here")
        return [{"id": i, "label": label} for i, label in llm.models(vendor)]

    return router
