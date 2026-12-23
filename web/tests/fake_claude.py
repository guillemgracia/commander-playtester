"""Stand-in for the Messages API: streams scripted replies and keeps the requests. Tests only."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCRIPT, REQUESTS = [], []


def text(t):
    return [{"type": "text", "text": t}], "end_turn"


def tool(name, args, tid="toolu_1"):
    return [{"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "tool_use", "id": tid, "name": name, "input": args}], "tool_use"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        REQUESTS.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        blocks, stop = SCRIPT.pop(0)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def event(kind, **data):
            self.wfile.write(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n".encode())
        event("message_start", message={"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6", "content": [],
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
