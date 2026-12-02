"""A local stand-in for api.specstream.ai with the reply shapes of the real API, null and empty fields included."""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeAPI(BaseHTTPRequestHandler):
    calls: list = []
    busy_once: set = set()
    empty_balance = False
    lock = threading.Lock()
    in_flight = 0
    most_in_flight = 0

    def log_message(self, *args):
        pass

    def _send(self, status, body, headers=None):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _enter(self):
        with FakeAPI.lock:
            FakeAPI.in_flight += 1
            FakeAPI.most_in_flight = max(FakeAPI.most_in_flight, FakeAPI.in_flight)
        time.sleep(0.05)

    def _leave(self):
        with FakeAPI.lock:
            FakeAPI.in_flight -= 1

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        FakeAPI.calls.append(("GET", url.path, q, self.headers.get("Authorization")))
        if not (self.headers.get("Authorization") or "").startswith("Bearer "):
            return self._send(402, {"x402Version": 2, "error": "PAYMENT-SIGNATURE header is required"})
        if FakeAPI.empty_balance:
            return self._send(402, {"error": {"code": "insufficient_balance", "message": "Your balance is empty."}})
        if url.path != "/v1/web-search":
            return self._send(404, {"error": {"code": "not_found", "message": url.path}})
        query = q.get("q", "")
        if query in FakeAPI.busy_once:
            FakeAPI.busy_once.discard(query)
            return self._send(429, {"error": {"code": "rate_limited", "message": "busy"}}, {"Retry-After": "0"})
        self._enter()
        try:
            name = query.replace(" official website", "").lower().replace(" ", "")
            sources = [] if name == "nobodyatall" else [
                {"url": f"https://www.linkedin.com/company/{name}", "title": "LinkedIn", "snippet": "", "site": None},
                {"url": f"https://www.{name}.com/about", "title": name, "snippet": "Official site", "site": f"{name}.com", "published": None},
            ]
            return self._send(200, {"data": {"request_id": "r1", "query": query, "kind": "fact", "answer": None, "sources": sources,
                                             "took_ms": 700, "price_usd": 0.001 if sources else 0, "request": query, "created_at": "2026-12-02T06:00:00Z"}})
        finally:
            self._leave()

    def do_POST(self):
        url = urllib.parse.urlsplit(self.path)
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        FakeAPI.calls.append(("POST", url.path, body, self.headers.get("Authorization")))
        if url.path != "/v1/extract":
            return self._send(404, {"error": {"code": "not_found", "message": url.path}})
        self._enter()
        try:
            results = []
            for u in body.get("urls", []):
                host = urllib.parse.urlsplit(u).hostname or ""
                if host.startswith("blocked"):
                    results.append({"url": u, "status": "blocked", "title": None, "text": "", "published": None, "emails": [], "links": None})
                    continue
                results.append({
                    "url": u, "status": "ok", "title": f"{host} | Home", "published": None, "read_from": "live",
                    "text": "# Welcome\n\nCookie settings\n\n" + f"{host} builds payment software for online businesses of every size, in 40 countries.\n",
                    "emails": [{"address": f"sales@{host}", "found_in": "text"}, {"address": f"sales@{host}", "found_in": "link"}],
                    "links": [{"url": f"https://www.linkedin.com/company/{host.split('.')[0]}/", "text": "LinkedIn"},
                              {"url": "https://twitter.com/intent/tweet", "text": "Share"},
                              {"url": f"https://x.com/{host.split('.')[0]}", "text": None},
                              {"url": None, "text": "broken"}],
                })
            return self._send(200, {"data": {"request_id": "r2", "results": results, "took_ms": 900, "price_usd": 0.0008 * len(results)}})
        finally:
            self._leave()


def start():
    FakeAPI.calls, FakeAPI.busy_once, FakeAPI.empty_balance, FakeAPI.most_in_flight = [], set(), False, 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeAPI)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"
