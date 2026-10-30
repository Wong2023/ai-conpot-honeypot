"""Controlled OpenAI-compatible endpoint used only by the private acceptance stack."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

lock = threading.Lock()
state = {"mode": "normal", "started": 0, "finished": 0, "active": 0, "peak": 0}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, code, value):
        data = json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        query = parse_qs(urlparse(self.path).query)
        with lock:
            if self.path.startswith("/control"):
                mode = query.get("mode", ["normal"])[0]
                if mode not in {"normal", "slow", "error", "malformed"}:
                    self.send(400, {"error": "unknown mode"})
                    return
                state["mode"] = mode
            value = dict(state)
        self.send(200, value)

    def do_POST(self):
        request = json.loads(
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
        )
        with lock:
            state["started"] += 1
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
            mode = state["mode"]
        try:
            if mode == "slow":
                time.sleep(20)
            if mode == "error":
                self.send(503, {"error": {"message": "Controlled test outage"}})
                return
            content = (
                "{invalid"
                if mode == "malformed"
                else json.dumps(
                    {
                        "30001": 65.0,
                        "30002": 2.6,
                        "30003": 55.0,
                        "engineer_comment": "Isolated migration validation response",
                    }
                )
            )
            self.send(
                200,
                {
                    "id": "migration-validation",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": request.get("model"),
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": content},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 1,
                        "completion_tokens": 1,
                        "total_tokens": 2,
                    },
                },
            )
        finally:
            with lock:
                state["active"] -= 1
                state["finished"] += 1


ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
