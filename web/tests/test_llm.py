import time
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import llm
from tests.test_app import main, web  # noqa: F401

SCHEMA = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"], "additionalProperties": False}
SCRIPT, REQUESTS = [], []      # answers as (status, text or error, finish_reason)
MODELS = [{"id": "models/big-1"}, {"id": "text-embedding-9"}, {"id": "no-json", "supported_parameters": ["tools"]}]


class Vendor(BaseHTTPRequestHandler):
    """Answers like an OpenAI-compatible service."""
    def log_message(self, *a): pass

    def reply(self, code, data, kind="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("x-bifrost-routing-info-provider", "gemini")
        self.send_header("x-bifrost-routing-info-model", "small")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply(200, json.dumps({"data": MODELS}).encode())

    def do_POST(self):
        REQUESTS.append({**json.loads(self.rfile.read(int(self.headers["Content-Length"]))), "auth": self.headers.get("Authorization")})
        code, text, end = SCRIPT.pop(0)
        if end == "raw": return self.reply(code, text.encode(), "text/html" if text.startswith("<") else "application/json")
        if end == "event": return self.reply(200, b"data: " + text.encode() + b"\n\n", "text/event-stream")      # an error in the middle of an answer
        if code != 200: return self.reply(code, json.dumps({"error": {"message": text}}).encode())
        chunks = [{"choices": [{"delta": {"content": c}}]} for c in text] + [{"choices": [{"delta": {}, "finish_reason": end}]},
                                                                            {"choices": [], "usage": {"prompt_tokens": 50, "completion_tokens": 7}}]
        self.reply(200, b": hello\n\n" + b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks) + b"data: [DONE]\n\n", "text/event-stream")


@pytest.fixture
def vendor(web, monkeypatch):
    monkeypatch.setattr(main.videos, "step", lambda *_: False)      # a waiting video would ask too
    main.db.run("DELETE FROM videos")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Vendor)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    main.db.run("DELETE FROM settings WHERE key LIKE 'secret:%' OR key LIKE 'llm%'")
    for name in llm.SECRETS.values(): monkeypatch.setenv(name, "")
    monkeypatch.setattr(main.llm, "stack", dict.fromkeys(llm.SECRETS, ""))
    monkeypatch.setattr(main.agent, "env", None)
    for v in llm.VENDORS.values():
        if v["url"]: monkeypatch.setitem(v, "url", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    SCRIPT.clear()
    REQUESTS.clear()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    main.db.run("DELETE FROM settings WHERE key LIKE 'secret:%' OR key LIKE 'llm%'")


def use(web, name):
    r = web.put("/api/llm", json={"tasks": {"videos": {"vendor": name, "model": "big-1"}}})
    main.llm.stack[name + "_key"] = "s3cret"
    assert r.status_code == 200 and "s3cret" not in r.text


@pytest.fixture(autouse=True)
def second_task(monkeypatch):
    monkeypatch.setattr(llm, "TASKS", {"videos": llm.TASKS["videos"], "second": "Does something else"})


@pytest.mark.parametrize("name", [k for k in llm.VENDORS if k not in ("custom", "gateway")])
def test_every_vendor_answers_in_the_schema(web, vendor, name):
    use(web, name)
    SCRIPT[:] = [(200, 'Sure: ```json\n{"n": 3}\n```', "stop")]
    a = main.llm.ask("second", "Count", SCHEMA, "Be brief")       # without a choice of its own it follows the transcripts
    assert a.data == {"n": 3} and a.usage == {"input": 50, "output": 7} and a.model == f"{name} big-1"
    sent = REQUESTS[0]
    assert sent["auth"] == "Bearer s3cret" and sent["messages"][0] == {"role": "system", "content": "Be brief"}
    assert sent["response_format"]["type"] == ("json_object" if name == "deepseek" else "json_schema")
    assert web.get(f"/api/llm/{name}/models").json() == [{"id": "big-1", "label": "big-1"}]


def test_looser_formats_and_one_correction(web, vendor):
    use(web, "openai")
    SCRIPT[:] = [(400, "response_format json_schema is not supported", None), (200, '{"n": "three"}', "stop"), (200, '{"n": 3}', "stop")]
    a = main.llm.ask("videos", "Count", SCHEMA)
    assert a.data == {"n": 3} and a.usage["output"] == 14
    assert [r["response_format"]["type"] for r in REQUESTS] == ["json_schema", "json_object", "json_object"]
    assert "could not be used" in REQUESTS[2]["messages"][0]["content"]


@pytest.mark.parametrize("script,kind,says", [
    ([(401, "bad", None)], llm.Blocked, "does not accept the key"), ([(429, "quota", None)] * 4, llm.Blocked, "limit was reached"),
    ([(404, "none", None)], llm.Blocked, "does not have the model"), ([(200, '{"n', "length")], llm.Problem, "larger output"),
    ([(400, "maximum context length is 8", None)], llm.Problem, "too long"), ([(200, "no", "stop")] * 2, llm.Problem, "Try another model"),
    ([(400, "odd", None)] * 3, llm.Problem, "refused the request")])
def test_failures_can_be_read(web, vendor, script, kind, says):
    use(web, "openai")
    SCRIPT[:] = script
    with pytest.raises(llm.Problem, match=says) as e: main.llm.ask("videos", "Count", SCHEMA)
    assert type(e.value) is kind


def test_a_model_that_reads_half_is_caught(web, vendor):
    use(web, "openai")
    SCRIPT[:] = [(200, '{"n": 3}', "stop")]
    with pytest.raises(llm.Problem, match="only the beginning"): main.llm.ask("videos", "word " * 1000, SCHEMA)


def test_settings(web, vendor):
    with pytest.raises(llm.Blocked, match="Claude account"): main.llm.ask("videos", "x", SCHEMA)
    assert "Portainer" in web.put("/api/llm", json={"keys": {"claude_token": "s3cret"}}).json()["detail"]
    main.db.set_setting("secret:claude_token", "s3cret")      # from when the app took keys
    main.llm.apply_claude()
    r = web.get("/api/llm")
    assert "s3cret" not in r.text and r.json()["secrets"]["claude_token"] == {"variable": "CLAUDE_CODE_OAUTH_TOKEN", "stack": False, "saved": True}
    assert main.agent.env["CLAUDE_CODE_OAUTH_TOKEN"] == "s3cret"
    main.llm.stack["anthropic_key"] = "stack"                 # one sign-in, and the stack's goes first
    main.llm.apply_claude()
    assert main.agent.env == {"CLAUDE_CODE_OAUTH_TOKEN": "", "ANTHROPIC_API_KEY": "stack"}
    main.llm.stack["anthropic_key"] = ""
    assert not web.put("/api/llm", json={"keys": {"claude_token": ""}}).json()["secrets"]["claude_token"]["saved"] and main.agent.env is None
    assert web.get("/api/llm/openai/models").status_code == 400
    for bad in ({"custom_url": "file:///x"}, {"keys": {"github_token": "x"}}, {"tasks": {"videos": {"vendor": "x", "model": "y"}}}):
        assert web.put("/api/llm", json=bad).status_code == 400
    custom = {"vendor": "custom", "model": "own"}
    assert web.put("/api/llm", json={"custom_url": vendor + "/", "tasks": {"second": custom}}).json()["tasks"][1]["vendor"] == "custom"
    SCRIPT[:] = [(200, '<think>{hm}</think>{"n": 1}', "stop")]
    assert main.llm.ask("second", "x", SCHEMA).data == {"n": 1} and REQUESTS[0]["auth"] is None
    assert web.put("/api/llm", json={"tasks": {"second": None}}).json()["tasks"][1]["follows"]


def test_the_stack_chooses_the_model(web, vendor, monkeypatch):
    use(web, "openai")
    def given(**kw): monkeypatch.setattr(main.llm, "given", {"vendor": "", "model": "", "custom_url": "", "next": "", **kw}); return web.get("/api/llm").json()
    r = given(vendor="Gemini", model="g-1", custom_url="http://pc:1/v1/")
    assert [(t["vendor"], t["model"], bool(t["stack"])) for t in r["tasks"]] == [("gemini", "g-1", True), ("gemini", "g-1", False)]
    assert r["custom_url"] == "http://pc:1/v1" and r["custom_url_stack"] == "CUSTOM_LLM_URL" and r["problems"] == []
    for bad in ({"vendor": "x", "model": "y"}, {"vendor": "openai"}, {"model": "y"}, {"custom_url": "pc"}):
        r = given(**bad)
        assert len(r["problems"]) == 1 and r["tasks"][0]["model"] == "big-1" and not r["custom_url_stack"]
    assert given(vendor="claude")["tasks"][0]["model"] == main.agent.model


def test_a_used_up_day_says_when_it_ends():
    text = json.dumps([{"error": {"code": 429, "message": "You exceeded your current quota\n* Quota exceeded for metric: x_free_tier_requests, limit: 20, model: gemini-4-helium\nPlease retry in 34.5s.",
                                  "details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}, {"retryDelay": "34s"}]}}])
    e = llm._failure("gemini", 429, text)
    assert str(e) == "Google Gemini's free limit of 20 requests a day is used up for gemini-4-helium" and 0 < e.until - time.time() <= 86400 and e.until % 86400 == 8 * 3600 + 300
    minute = llm._failure("gemini", 429, text.replace("PerDay", "PerMinute"))
    assert "a minute" in str(minute) and minute.until - time.time() < 61


def quota(model): return (429, f"Quota exceeded: requests per day, limit: 20, model: {model}", None)


def test_the_next_model_takes_over_until_the_limit_renews(web, vendor):
    use(web, "gemini")
    body = {"next": [{"vendor": "openrouter", "model": "x/y:free"}, {"vendor": "openai", "model": "o"}, {"vendor": "gemini", "model": "small"}]}
    r = web.put("/api/llm", json=body).json()
    assert [(x["model"], x["ready"], x["paid"]) for x in r["next"]] == [("x/y:free", False, False), ("o", False, True), ("small", True, False)]
    SCRIPT[:] = [quota("big-1"), (200, '{"n": 1}', "stop"), (200, '{"n": 2}', "stop")]
    assert main.llm.ask("videos", "x", SCHEMA).model == "gemini small"      # the ones without a key are passed over
    assert main.llm.ask("videos", "x", SCHEMA).data == {"n": 2} and [r["model"] for r in REQUESTS] == ["big-1", "small", "small"]
    assert "limit was reached" in web.get("/api/llm").json()["first"]["why"]
    main.llm.resting["gemini", "big-1"] = (time.time() - 1, "over")         # renewed
    SCRIPT[:] = [(200, '{"n": 3}', "stop")] * 2
    assert main.llm.ask("videos", "x", SCHEMA).model == "gemini big-1"
    assert main.llm.ask("videos", "x", SCHEMA, prefer="gemini small").model == "gemini small"      # a game keeps its model
    SCRIPT[:] = [quota("big-1"), quota("small")]
    with pytest.raises(llm.Blocked, match="big-1.*small"): main.llm.ask("videos", "x", SCHEMA)
    n = len(REQUESTS)
    with pytest.raises(llm.Blocked): main.llm.ask("videos", "x", SCHEMA)
    assert len(REQUESTS) == n and main.llm.using == {}
    web.put("/api/llm", json={"next": []})
    assert not main.llm.resting and web.get("/api/llm").json()["next"] == []


def test_a_weak_stand_in_does_not_lose_the_game(web, vendor):
    use(web, "gemini")
    web.put("/api/llm", json={"next": [{"vendor": "gemini", "model": "small"}]})
    SCRIPT[:] = [quota("big-1"), (200, "no", "stop"), (200, "no", "stop")]
    with pytest.raises(llm.Later, match="better model"): main.llm.ask("videos", "x", SCHEMA)


def test_only_free_models_take_over_by_themselves(web, vendor, monkeypatch):
    use(web, "openai")
    assert web.get("/api/llm").json()["next"] == []
    use(web, "gemini")
    r = web.get("/api/llm").json()
    assert {x["vendor"] for x in r["next"]} == {"gemini"} and r["next_stack"] is None and main.llm.chain("second") == main.llm.chain("videos")
    monkeypatch.setitem(main.llm.given, "next", "openrouter:a/b:free, claude, nobody:x")
    r = web.get("/api/llm").json()
    assert [(x["vendor"], x["model"]) for x in r["next"]] == [("openrouter", "a/b:free"), ("claude", main.agent.model)]
    assert r["next_stack"] == "LLM_FALLBACK" and "nobody:x is not used" in r["problems"][0]


@pytest.fixture
def gateway(web, vendor, monkeypatch):
    monkeypatch.setitem(main.llm.given, "gateway", vendor + "/v1")
    monkeypatch.setitem(main.llm.stack, "gateway_key", "sk-bf-x")


def refusal(code, said, kind=None): return (code, json.dumps({"type": kind, "error": {"message": said}}), "raw")


def test_the_gateway_picks_the_model(web, vendor, gateway):
    use(web, "openai")
    SCRIPT[:] = [(200, '{"n": 3}', "stop")] * 2
    a = main.llm.ask("videos", "Count", SCHEMA)
    assert a.data == {"n": 3} and a.model == "gemini small" and REQUESTS[0]["model"] == "synthesis" and REQUESTS[0]["auth"] == "Bearer sk-bf-x"
    assert main.llm.ask("videos", "Count", SCHEMA, prefer="openrouter a/b:free") and REQUESTS[1]["model"] == "synthesis"      # so its stand-ins apply
    r = web.get("/api/llm").json()
    assert r["gateway"] == vendor + "/v1" and r["next"] == [] and r["tasks"][0]["stack"] == "GATEWAY_URL" and "sk-bf-x" not in json.dumps(r)
    assert "gateway" not in [v["id"] for v in r["vendors"]] and main.llm.using == {}


def test_the_gateway_is_asked_with_a_gap(web, vendor, gateway, monkeypatch):
    slept, me = [], threading.current_thread()
    monkeypatch.setattr(llm.time, "sleep", lambda s: slept.append(s) if threading.current_thread() is me else None)      # the app's own threads sleep too
    monkeypatch.setattr(llm, "PACE", 100)      # the stand-in says it read 50, so half a minute
    monkeypatch.setattr(main.llm, "free_at", 0)
    SCRIPT[:] = [(200, '{"n": 3}', "stop")] * 2 + [refusal(503, "overloaded"), (200, '{"n": 3}', "stop")]
    main.llm.ask("videos", "x", SCHEMA)
    assert slept == []
    main.llm.ask("videos", "x", SCHEMA)
    assert len(slept) == 1 and 29 < slept[0] <= 30
    main.llm.free_at = 0      # nobody really slept here, so the last wait would come on top
    with pytest.raises(llm.Blocked): main.llm.ask("videos", "x" * 4000, SCHEMA)
    main.llm.ask("videos", "x", SCHEMA)
    assert 59 < slept[-1] <= 60      # a failure counts too, by the length of the text


def test_a_limit_a_minute_is_a_short_wait(web, vendor, gateway, monkeypatch):
    monkeypatch.setattr(main.llm, "limits", {})
    def wait(answer):
        SCRIPT[:] = [answer]
        with pytest.raises(llm.Blocked, match="reached their limit|no answer from its models") as e: main.llm.ask("videos", "x", SCHEMA)
        return round(e.value.until - time.time())
    minute = refusal(429, "Quota exceeded for metric: input_token_count, limit: 250000\nPlease retry in 39s")
    assert [wait(minute) for _ in range(4)] == [65, 300, 3600, 3600]      # still there: it is a limit a day
    SCRIPT[:] = [(200, '{"n": 3}', "stop")]
    main.llm.ask("videos", "x", SCHEMA)
    assert wait(minute) == 65
    monkeypatch.setattr(main.llm, "limits", {})
    assert wait(refusal(429, "Quota exceeded: requests per day")) == llm.PROBE
    monkeypatch.setattr(main.llm, "limits", {})
    assert [wait(refusal(503, "overloaded")) for _ in range(3)] == [65, 300, 3600]


@pytest.mark.parametrize("answer,says", [
    (refusal(401, "virtual key is required"), "GATEWAY_KEY must be"), (refusal(403, "Model 'x' is not allowed"), "does not allow"),
    (refusal(429, "Quota exceeded, retry in 39s"), "reached their limit"), (refusal(503, "overloaded"), "no answer from its models"),
    (refusal(502, "all configured keys", "upstream_credentials_exhausted"), "key inside the LLM gateway"),
    (refusal(400, "failed to get config for provider openai: not found"), "does not have the model"),
    ((404, "<html>Not here</html>", "raw"), "Something else than"), ((502, "<html>Bad gateway</html>", "raw"), "not ready")])
def test_a_gateway_that_cannot_answer_pauses_the_queue(web, vendor, gateway, answer, says):
    SCRIPT[:] = [answer]
    with pytest.raises(llm.Blocked, match=says) as e: main.llm.ask("videos", "x", SCHEMA)
    assert type(e.value) is llm.Blocked and len(REQUESTS) == 1


def test_a_limit_a_day_waits_as_long_as_the_vendor_says(web, vendor, gateway, monkeypatch):
    monkeypatch.setattr(main.llm, "limits", {})
    text = "You exceeded your current quota. " * 12 + "\n* Quota exceeded for metric: generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 20, model: gemini-x\nPlease retry in 17h50m3.2s."
    SCRIPT[:] = [(429, json.dumps({"error": {"message": text}, "extra_fields": {"retry_after_ms": 300000}}), "raw")]
    with pytest.raises(llm.Blocked, match=r"free quota is used up \(20 requests a day for gemini-x\)") as e: main.llm.ask("videos", "x", SCHEMA)
    assert e.value.daily and 17.8 * 3600 < e.value.renews - time.time() < 17.9 * 3600 and 2690 < e.value.until - time.time() <= llm.PROBE      # a fallback may work sooner
    assert [llm._asked_wait(f"Please retry in {t}") for t in ("39.5s", "2m3s", "850ms", "1h")] == [39.5, 123, 0, 3600]


def test_requests_are_counted_and_broken_answers_wait(web, vendor, gateway, monkeypatch):
    main.db.run("DELETE FROM requests")
    monkeypatch.setattr(main.llm, "limits", {})
    monkeypatch.setattr(main.llm, "free_at", 0)
    lost = lambda said: (200, json.dumps({"error": {"message": said}}), "event")  # noqa: E731
    SCRIPT[:] = [(200, '{"n": 3}', "stop")] * 2 + [refusal(503, "overloaded"), lost("Network connection lost."), lost("Quota exceeded for this model"), lost("maximum context length is 8")]
    for _ in range(2): main.llm.ask("videos", "x", SCHEMA)
    said = []
    for _ in range(4):
        main.llm.free_at = 0
        with pytest.raises(llm.Problem) as e: main.llm.ask("videos", "x", SCHEMA)
        said.append(type(e.value))
    assert said == [llm.Blocked, llm.Broken, llm.Blocked, llm.Problem]
    (day,) = web.get("/api/videos").json()["requests"]
    assert [(r["rule"], r["model"], r["answered"], r["failed"], r["silent"]) for r in day["rows"]] == [("synthesis", "gemini small", 2, 0, 0), ("synthesis", "", 0, 3, 1)]
    assert day["since"] <= time.time() < day["since"] + 86400 + 600


def test_the_former_name_still_works(web, vendor, gateway, monkeypatch):
    monkeypatch.setattr(main.llm, "free_at", 0)
    unknown = refusal(400, "could not auto resolve a provider for the request")
    SCRIPT[:] = [unknown, unknown, (200, '{"n": 3}', "stop")]
    assert main.llm.ask("rebuild", "x", SCHEMA).data == {"n": 3} and [r["model"] for r in REQUESTS] == ["reconstruction", "synthesis", "transcripts"]
    SCRIPT[:] = [unknown, unknown]
    with pytest.raises(llm.Blocked, match='no rule for "synthesis"'): main.llm.ask("videos", "x", SCHEMA)


def test_a_gateway_that_is_down_or_half_set_up(web, vendor, gateway, monkeypatch):
    SCRIPT[:] = [refusal(400, "The input token count exceeds the maximum number of tokens allowed")]
    with pytest.raises(llm.Problem, match="too long") as e: main.llm.ask("videos", "x", SCHEMA)
    assert type(e.value) is llm.Problem      # the game is at fault, so the others go on
    monkeypatch.setitem(main.llm.given, "gateway", "http://127.0.0.1:9")
    assert main.llm.gateway() == "http://127.0.0.1:9/v1"
    with pytest.raises(llm.Blocked, match="cannot be reached at http://127.0.0.1:9/v1"): main.llm.ask("videos", "x", SCHEMA)
    monkeypatch.setitem(main.llm.stack, "gateway_key", "")
    with pytest.raises(llm.Blocked, match="GATEWAY_KEY"): main.llm.ask("videos", "x", SCHEMA)
    assert any("GATEWAY_KEY is missing" in p for p in web.get("/api/llm").json()["problems"])
    monkeypatch.setitem(main.llm.given, "gateway", "frodo:8090")
    assert not main.llm.gateway() and any("GATEWAY_URL is not used" in p for p in web.get("/api/llm").json()["problems"])


def test_a_slow_model_is_given_up(web, vendor, gateway, monkeypatch):
    """Whether it says nothing at all, or only sends signs of life."""
    gate = threading.Event()

    def do_POST(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for _ in range(100):
            if gate.wait(.05): return
            if alive:
                try: self.wfile.write(b": still here\n\n")
                except OSError: return
    monkeypatch.setattr(Vendor, "do_POST", do_POST)
    monkeypatch.setattr(llm, "SILENT", .4)
    for alive in (False, True):
        began = time.time()
        with pytest.raises(llm.Slow, match="gave no answer"): main.llm.ask("videos", "x", SCHEMA)
        assert time.time() - began < 3 and main.llm.using == {}
    gate.set()


def test_two_tasks_share_the_gap(monkeypatch):
    slept, me = [], threading.current_thread()
    monkeypatch.setattr(llm.time, "sleep", lambda s: slept.append(s) if threading.current_thread() is me else None)      # the app's own threads sleep too
    monkeypatch.setattr(main.llm, "free_at", 0)
    for _ in range(3): main.llm._pace(10)      # none of them has been answered yet
    assert [round(s) for s in slept] == [10, 20]
