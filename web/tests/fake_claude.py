"""Stand-in for the Messages API: streams scripted replies and keeps the requests. Tests only."""
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCRIPT, REQUESTS = [], []
LIMITS = {"status": "rejected", "reset": int(time.time()) + 9000, "representative-claim": "five_hour",
          "5h-status": "rejected", "5h-reset": int(time.time()) + 9000, "5h-utilization": "1.0",
          "7d-status": "allowed", "7d-reset": int(time.time()) + 99999, "7d-utilization": "0.03"}


def text(t):
    return [{"type": "text", "text": t}], "end_turn"


def tool(name, args, tid="toolu_1"):
    return [{"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "tool_use", "id": tid, "name": "mcp__app__" + name, "input": args}], "tool_use"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(404)
        self.end_headers()
    do_HEAD = do_GET

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        REQUESTS.append({**body, "auth": self.headers.get("authorization"), "key": self.headers.get("x-api-key")})
        blocks, stop = SCRIPT[0]
        if not isinstance(stop, int):      # an error stays, since Claude Code tries again
            SCRIPT.pop(0)
        if stop == "slow":
            time.sleep(20)
        if isinstance(stop, int):
            self.send_response(stop)
            self.send_header("Content-Type", "application/json")
            for k, v in LIMITS.items() if stop == 429 else ():
                self.send_header("anthropic-ratelimit-unified-" + k, str(v))
            self.end_headers()
            return self.wfile.write(json.dumps({"type": "error", "error": {"type": blocks, "message": blocks}}).encode())
        self.send_response(200)
        for k, v in {**LIMITS, "status": "allowed", "5h-status": "allowed", "5h-utilization": "0.12"}.items():
            self.send_header("anthropic-ratelimit-unified-" + k, str(v))
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def event(kind, **data):
            self.wfile.write(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n".encode())
        event("message_start", message={"id": "msg_1", "type": "message", "role": "assistant", "model": REQUESTS[-1]["model"], "content": [],
                                        "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}})
        for i, b in enumerate(blocks):
            if b["type"] == "text":
                event("content_block_start", index=i, content_block={"type": "text", "text": ""})
                event("content_block_delta", index=i, delta={"type": "text_delta", "text": b["text"]})
            elif b["type"] == "thinking":
                event("content_block_start", index=i, content_block={"type": "thinking", "thinking": "", "signature": ""})
                event("content_block_delta", index=i, delta={"type": "signature_delta", "signature": b["signature"]})
            else:
                event("content_block_start", index=i, content_block={**b, "input": {}})
                event("content_block_delta", index=i, delta={"type": "input_json_delta", "partial_json": json.dumps(b["input"])})
            event("content_block_stop", index=i)
        event("message_delta", delta={"stop_reason": stop, "stop_sequence": None}, usage={"output_tokens": 5})
        event("message_stop")


def serve(port):
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
