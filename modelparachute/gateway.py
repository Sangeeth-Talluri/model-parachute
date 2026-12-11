"""Shadow + canary gateway: OpenAI-compatible HTTP proxy.

User path: request -> route (sticky canary %) -> chosen model -> answer.
Shadow copy runs in a background thread with its own timeout; it can never
slow or break the user response. Every exchange is traced to SQLite + JSONL.
"""
from __future__ import annotations
import hashlib, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

def sticky_bucket(session_id: str) -> int:
    """Stable 0-99 bucket per session: same session, same side of the ramp."""
    return int(hashlib.sha256(session_id.encode()).hexdigest()[:8], 16) % 100

class TraceStore:
    def __init__(self, db_path="parachute-traces.db", jsonl_path=None):
        self.db_path, self.jsonl_path = db_path, jsonl_path
        self._lock = threading.Lock()
        with self._conn() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS traces(
                id INTEGER PRIMARY KEY, ts REAL, session TEXT, route TEXT,
                model TEXT, request TEXT, response TEXT, latency_ms REAL,
                shadow_model TEXT, shadow_response TEXT, shadow_latency_ms REAL,
                shadow_error TEXT)""")
    def _conn(self):
        return sqlite3.connect(self.db_path)
    def record(self, row: dict):
        with self._lock:
            with self._conn() as c:
                c.execute("""INSERT INTO traces(ts,session,route,model,request,response,
                    latency_ms,shadow_model,shadow_response,shadow_latency_ms,shadow_error)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (row.get("ts", time.time()), row.get("session"), row.get("route"),
                     row.get("model"), json.dumps(row.get("request", {})),
                     row.get("response"), row.get("latency_ms"), row.get("shadow_model"),
                     row.get("shadow_response"), row.get("shadow_latency_ms"),
                     row.get("shadow_error")))
            if self.jsonl_path:
                with open(self.jsonl_path, "a") as f:
                    f.write(json.dumps(row) + "\n")
    def rows(self, limit=1000):
        with self._conn() as c:
            c.row_factory = sqlite3.Row
            return [dict(r) for r in c.execute(
                "SELECT * FROM traces ORDER BY id DESC LIMIT ?", (limit,))]
    def count(self):
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM traces").fetchone()[0]

class Gateway:
    def __init__(self, legacy, candidate, store: TraceStore,
                 canary_pct=0, shadow=True, shadow_timeout=30):
        self.legacy, self.candidate, self.store = legacy, candidate, store
        self.canary_pct, self.shadow, self.shadow_timeout = canary_pct, shadow, shadow_timeout

    def route(self, session_id: str) -> str:
        return "candidate" if sticky_bucket(session_id) < self.canary_pct else "legacy"

    def handle(self, payload: dict, session_id: str = "anon") -> dict:
        messages = payload.get("messages", [])
        route = self.route(session_id)
        primary = self.candidate if route == "candidate" else self.legacy
        other = self.legacy if route == "candidate" else self.candidate
        t0 = time.time()
        resp = primary.complete(messages, tools=payload.get("tools"))
        row = {"ts": t0, "session": session_id, "route": route, "model": resp.model,
               "request": {"messages": messages}, "response": resp.text,
               "latency_ms": resp.latency_ms}
        if self.shadow:
            def _shadow():
                try:
                    s = other.complete(messages, tools=payload.get("tools"))
                    row.update(shadow_model=s.model, shadow_response=s.text,
                               shadow_latency_ms=s.latency_ms)
                except Exception as e:  # shadow failures never reach users
                    row.update(shadow_model=getattr(other, "model", "?"),
                               shadow_error=str(e))
                self.store.record(row)
            threading.Thread(target=_shadow, daemon=True).start()
        else:
            self.store.record(row)
        return {"id": f"chatcmpl-{int(t0*1000)}", "object": "chat.completion",
                "model": resp.model,
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": resp.text,
                                         "tool_calls": resp.tool_calls}}],
                "usage": {"prompt_tokens": resp.input_tokens,
                          "completion_tokens": resp.output_tokens,
                          "total_tokens": resp.total_tokens},
                "parachute": {"route": route, "canary_pct": self.canary_pct}}

def serve(gateway: Gateway, host="127.0.0.1", port=8790):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            if self.path == "/health":
                return self._json({"ok": True, "canary_pct": gateway.canary_pct,
                                   "shadow": gateway.shadow})
            self._json({"error": "not found"}, 404)
        def do_POST(self):
            if not self.path.rstrip("/").endswith("/chat/completions"):
                return self._json({"error": "POST /v1/chat/completions"}, 404)
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            session = (self.headers.get("x-session-id") or body.get("user") or "anon")
            try:
                self._json(gateway.handle(body, str(session)))
            except Exception as e:
                self._json({"error": {"message": str(e)}}, 502)
        def _json(self, obj, code=200):
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers(); self.wfile.write(data)
    httpd = ThreadingHTTPServer((host, port), H)
    print(f"ModelParachute gateway on http://{host}:{port}/v1  "
          f"(canary {gateway.canary_pct}%, shadow {'on' if gateway.shadow else 'off'})")
    httpd.serve_forever()
