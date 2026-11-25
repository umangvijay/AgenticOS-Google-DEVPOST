"""Phase 1/2 controlled shop site (§6 acceptance target + §2.6 demo).

Runs inside the api container on 0.0.0.0:8777 — reachable by the browser
worker and the egress path as http://api:8777.

Routes:
  GET  /                → landing: search form
  GET  /search?q=...    → results page: scrollable list, fresh RESULT CODE
                          near the bottom-edge control, query echoed
  GET  /data            → the current shop items (mutable via PUT)
  PUT  /data            → replace the items (§2.6: change data after forge)
  GET  /gen-code?q=...  → fresh verification code for that query
  GET  /openapi.json    → machine-readable API definition (Phase 3 §3.1.2:
                          forge from an API definition, not a website)
  GET  /health          → { up: true, items: N }

The RESULT CODE is derived ONLY from data the site generates after the
search (HMAC of query + counter + timestamp). It never appears in the
chat prompt, so a correct agent answer proves the page was actually
read.
"""
import hashlib
import hmac
import json
from html import escape
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

_SECRET = b"controlled-site-secret-phase1"
_COUNTER = {"n": 0}
_LOCK = threading.Lock()

_SHOP_DATA = {
    "items": [
        {"title": "Notebook, spiral, A5", "id": "item-1", "category": "Stationery", "score": 3.90},
        {"title": "Blue notebook, hardcover, A4", "id": "item-2", "category": "Stationery", "score": 7.90},
        {"title": "Ballpoint pen, 12-pack", "id": "item-3", "category": "Stationery", "score": 2.50},
    ]}


def _search(q):
    ql = (q or "").lower()
    items = _SHOP_DATA["items"]
    matches = [(i["title"], i["category"], i["score"]) for i in items
               if ql in i["title"].lower() or ql in i.get("category", "").lower()]
    return matches or [(i["title"], i["category"], i["score"]) for i in items[:3]]


def _fresh_code(q):
    with _LOCK:
        _COUNTER["n"] += 1
        n = _COUNTER["n"]
    stamp = int(time.time() * 1000)
    msg = (str(q) + "|" + str(n) + "|" + str(stamp)).encode("utf-8")
    digest = hmac.new(_SECRET, msg, hashlib.sha256).hexdigest()[:10]
    return "CODE-" + digest[:4].upper() + "-" + digest[4:8].upper() + "-" + str(n).zfill(3)


_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<title>Controlled Shop</title>
<style>
  body {{ font-family: Arial, sans-serif; margin: 0; }}
  header {{ background: #123; color: #fff; padding: 18px 24px; }}
  main {{ padding: 16px 24px; min-height: 1400px; }}
  .item {{ border: 1px solid #ccc; border-radius: 6px; padding: 10px 14px; margin: 10px 0; }}
  .item h3 {{ margin: 0 0 4px; }}
  .score {{ font-weight: 700; }}
  .code {{ font-size: 20px; font-weight: 700; letter-spacing: 2px;
          background: #fffbe6; border: 2px solid #d4a017; padding: 10px 18px;
          border-radius: 8px; display: inline-block; }}
  #bottom-bar {{ position: sticky; bottom: 0; background: #eef; padding: 14px 24px;
                border-top: 2px solid #99a; }}
</style></head><body>
<header><h1>Controlled Shop</h1>
<form action="/search" method="get">
  <input id="q" name="q" placeholder="Search the shop" value="{query}" />
  <button id="search" type="submit">Search</button>
</form></header>
<main>
  <h2 id="results-title">Results for &ldquo;{query}&rdquo;</h2>
  <p id="match-count">{n} item(s) matched</p>
  {items}
  <div style="height: 500px"></div>
  <div id="result-code-block">
    <p>Verification code for this search (changes on every search):</p>
    <div class="code" id="result-code">{code}</div>
  </div>
</main>
<div id="bottom-bar">
  <span>Bottom-edge control:</span>
  <button id="refresh-code" onclick="location.reload()">Refresh code</button>
  <span id="page-bottom-marker">&mdash; end of results &mdash;</span>
</div>
</body></html>"""


_FEEDS = {
    "a": {"records": [
        {"id": "fw-2211", "title": "Firmware Security Intern", "employer": "Bixel Dynamics",
         "url": "http://sandtable-controlled-site:8777/jobs/fw-2211", "remote": True, "open": True},
        {"id": "sh-905", "title": "Shared Robotics Intern", "employer": "Kestrel Robotics",
         "url": "http://sandtable-controlled-site:8777/jobs/sh-905", "remote": True, "open": True},
    ]},
    "b": {"records": [
        {"id": "ml-3307", "title": "ML Platform Intern", "employer": "Vector Fields",
         "url": "http://sandtable-controlled-site:8777/jobs/ml-3307", "remote": True, "open": True},
        {"id": "sh-905", "title": "Shared Robotics Intern", "employer": "Kestrel Robotics",
         "url": "http://sandtable-controlled-site:8777/jobs/sh-905", "remote": True, "open": True},
    ]},
}
_TRACKER = {"records": [], "write_attempts": 0}

_JOBS = {
    "a": {"records": [
        {"id": "fx-4410", "title": "FRESH Data Platform Intern", "employer": "Lumen Analytics",
         "url": "http://sandtable-controlled-site:8777/jobs/fx-4410", "remote": True, "open": True},
        {"id": "fw-2211", "title": "Firmware Security Intern", "employer": "Bixel Dynamics",
         "url": "http://sandtable-controlled-site:8777/jobs/fw-2211", "remote": True, "open": True},
        {"id": "sh-905", "title": "Shared Robotics Intern", "employer": "Kestrel Robotics",
         "url": "http://sandtable-controlled-site:8777/jobs/sh-905", "remote": True, "open": True},
    ]},
    "b": {"records": [
        {"id": "ml-3307", "title": "ML Platform Intern", "employer": "Vector Fields",
         "url": "http://sandtable-controlled-site:8777/jobs/ml-3307", "remote": True, "open": True},
        {"id": "sh-905", "title": "Shared Robotics Intern", "employer": "Kestrel Robotics",
         "url": "http://sandtable-controlled-site:8777/jobs/sh-905", "remote": True, "open": True},
    ]},
}

_JOBS_DATA = {'jobs': [{'id': 'j1', 'title': 'Software Engineering Intern — Backend', 'employer': 'Northwind Labs', 'location': 'Remote (US)', 'remote': True, 'open': True, 'url': 'http://sandtable-controlled-site:8777/jobs/j1', 'posted_at': '2026-11-18'}, {'id': 'j2', 'title': 'Software Engineering Intern — Platform', 'employer': 'Contoso Systems', 'location': 'Berlin, DE', 'remote': False, 'open': True, 'url': 'http://sandtable-controlled-site:8777/jobs/j2', 'posted_at': '2026-11-19'}, {'id': 'j3', 'title': 'Software Engineer Intern — Infrastructure', 'employer': 'Globex', 'location': 'Remote (EU)', 'remote': True, 'open': False, 'url': 'http://sandtable-controlled-site:8777/jobs/j3', 'posted_at': '2026-11-10'}, {'id': 'j4', 'title': 'Site Reliability Engineering Intern', 'employer': 'Initech', 'location': 'Remote (global)', 'remote': True, 'open': True, 'url': 'http://sandtable-controlled-site:8777/jobs/j4', 'posted_at': '2026-11-20'}]}

_OPENAPI_SPEC = {
    "openapi": "3.0.3",
    "info": {"title": "Controlled Shop API", "version": "1.0.0",
             "description": "Machine-readable definition for the controlled shop test service."},
    "servers": [{"url": "/"}],
    "paths": {
        "/data": {"get": {
            "operationId": "listData",
            "summary": "List the current shop items",
            "responses": {"200": {"description": "The shop items array"}}}},
        "/gen-code": {"get": {
            "operationId": "genCode",
            "summary": "Generate a fresh verification code for a query",
            "parameters": [{"name": "q", "in": "query", "required": True,
                            "schema": {"type": "string"}}],
            "responses": {"200": {"description": "A fresh verification code"}}}},
        "/feeds/a": {"get": {
            "operationId": "listFeedA",
            "summary": "Read feed A (fresh records)",
            "responses": {"200": {"description": "Feed A records"}}}},
        "/feeds/b": {"get": {
            "operationId": "listFeedB",
            "summary": "Read feed B (fresh records)",
            "responses": {"200": {"description": "Feed B records"}}}},
        "/tracker": {"post": {
            "operationId": "updateTracker",
            "summary": "Upsert records into the tracker (dedup by id)",
            "requestBody": {"content": {"application/json": {"schema": {
                "type": "object",
                "properties": {"records": {"type": "array", "items": {
                    "type": "object", "properties": {
                        "id": {"type": "string"}, "title": {"type": "string"}}}}}}}}},
            "responses": {"200": {"description": "Tracker updated"}}}},
        "/jobs": {"get": {
            "operationId": "listJobs",
            "summary": "List currently open internship postings; pass remote=true for remote-only",
            "parameters": [{"name": "remote", "in": "query", "required": False,
                            "schema": {"type": "string"}}],
            "responses": {"200": {"description": "Open postings with employer, location, remote flag and link"}}}},
    },
}


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alives: rapid probes raced HTTP/1.0 closes

    def log_message(self, *a):
        pass

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/openapi.json":
            body = json.dumps(_OPENAPI_SPEC).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif parsed.path == "/data":
            body = json.dumps(_SHOP_DATA["items"]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif parsed.path == "/gen-code":
            q = (parse_qs(parsed.query).get("q") or [""])[0]
            body = json.dumps({"q": q, "code": _fresh_code(q)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif parsed.path == "/tracker":
            with _LOCK:
                body = json.dumps(_TRACKER).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif parsed.path == "/feeds/a":
            body = json.dumps(_FEEDS["a"]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif parsed.path == "/feeds/b":
            body = json.dumps(_FEEDS["b"]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif parsed.path == "/jobs":
            import json as _json
            remote_only = (parse_qs(parsed.query).get("remote") or [""])[0] in ("1", "true", "yes")
            jobs = [j for j in _JOBS_DATA["jobs"] if j["open"] and
                    (j["remote"] or not remote_only)]
            body = _json.dumps({"jobs": jobs}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif parsed.path == "/health":
            body = json.dumps({"up": True, "items": len(_SHOP_DATA["items"])}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif parsed.path in ("/", "/search"):
            q = (parse_qs(parsed.query).get("q") or [""])[0]
            items = _search(q) if parsed.path == "/search" else [
                (i["title"], i["category"], i["score"]) for i in _SHOP_DATA["items"]]
            n = len(items)
            code = _fresh_code(q or "(landing)")
            query = escape(q)
            rows = "\n".join(
                '<div class="item"><h3>' + escape(t) + '</h3>'
                '<p>' + escape(c) + ' \u00b7 <span class="score">$' + format(p, '.2f') + '</span></p></div>'
                for (t, c, p) in items)
            body = _PAGE.format(query=query, n=n, items=rows, code=code).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def do_PUT(self):
        parsed = urlparse(self.path)
        if parsed.path != "/data":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            new_items = json.loads(self.rfile.read(length))
            _SHOP_DATA["items"] = [
                {**i, "title": str(i["title"]), "category": str(i.get("category", "")),
                 "score": float(i.get("score", 0))} for i in new_items]
            body = json.dumps({"ok": True, "count": len(_SHOP_DATA["items"])}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception:
            self.send_error(400)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/tracker":
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            items = body.get("records") or body.get("items") or []
            if not isinstance(items, list):
                items = [items]
            with _LOCK:
                _TRACKER["write_attempts"] += 1
                for item in items:
                    if isinstance(item, dict) and item.get("id"):
                        existing = next((r for r in _TRACKER["records"]
                                         if r.get("id") == item["id"]), None)
                        if existing:
                            existing.update(item)
                        else:
                            _TRACKER["records"].append(dict(item))
                out = json.dumps({"ok": True, "count": len(_TRACKER["records"])}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return
        if parsed.path != "/gen-code":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        q = (parse_qs(raw.decode()).get("q") or [""])[0]
        body = json.dumps({"q": q, "code": _fresh_code(q)}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 8777), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(10_000_000)
