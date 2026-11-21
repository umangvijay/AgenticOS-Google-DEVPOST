"""Phase 1 controlled search site (§6 acceptance target).

Reachable on the compose network as http://api:8777 (runs inside the api
container). Contract the Phase 1 sequence checks:

- GET  /                 → search form (field + submit)
- GET  /search?q=...     → results page: scrollable list, a fresh RESULT
                           CODE rendered near the bottom-edge control, and
                           the queried term echoed on the page
- POST /gen-code {q}     → returns a fresh code for that search (the site
                           itself verifies the code the agent reports)

The code is derived ONLY from data the site generates after the search
(HMAC of the query + a per-request counter persisted in memory) — it is
never present in the chat prompt, so a correct agent answer proves the
page was actually read.
"""
import hashlib
import hmac
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

_SECRET = b"controlled-site-secret-phase1"
_COUNTER = {"n": 0}
_LOCK = threading.Lock()

_ITEMS = [
    ("Notebook, spiral, A5 — dotted", "Stationery", 4.50),
    ("Blue notebook, hardcover, A4", "Stationery", 7.90),
    ("Ballpoint pen, 12-pack", "Stationery", 3.20),
    ("Desk organizer, bamboo", "Office", 14.00),
    ("Sticky notes, assorted colors", "Office", 2.80),
    ("Highlighter set, pastel", "Stationery", 5.60),
    ("Whiteboard markers, 4-pack", "Office", 6.10),
    ("Leather notebook cover", "Stationery", 19.90),
    ("Recycled paper notebook, A4", "Stationery", 4.10),
    ("Blue notebook, soft cover, pocket", "Stationery", 5.30),
    ("Mechanical pencil, 0.5mm", "Stationery", 3.90),
    ("Stapler, heavy duty", "Office", 11.50),
]

_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<title>Controlled Shop</title>
<style>
  body {{ font-family: Arial, sans-serif; margin: 0; }}
  header {{ background: #123; color: #fff; padding: 18px 24px; }}
  main {{ padding: 16px 24px; min-height: 1400px; }}
  .item {{ border: 1px solid #ccc; border-radius: 6px; padding: 10px 14px; margin: 10px 0; }}
  .item h3 {{ margin: 0 0 4px; }}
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
  <h2 id="results-title">Results for “{query}”</h2>
  <p id="match-count">{n} item(s) matched</p>
  {items}
  <div style="height: 500px"></div> <!-- forces scrolling -->
  <div id="result-code-block">
    <p>Verification code for this search (changes on every search):</p>
    <div class="code" id="result-code">{code}</div>
  </div>
</main>
<div id="bottom-bar">
  <span>Bottom-edge control:</span>
  <button id="refresh-code" onclick="alert('Code refreshed: ' + document.getElementById('result-code').textContent)">Refresh code</button>
  <span id="page-bottom-marker">— end of results —</span>
</div>
</body></html>"""


def _search(q: str):
    ql = q.lower()
    return [(t, c, p) for (t, c, p) in _ITEMS
            if ql in t.lower() or ql in c.lower()] or [
        ("No direct match — showing catalog", "Catalog", 0.0)]


def _fresh_code(q: str) -> str:
    with _LOCK:
        _COUNTER["n"] += 1
        n = _COUNTER["n"]
    stamp = int(time.time() * 1000)
    digest = hmac.new(_SECRET, f"{q}|{n}|{stamp}".encode(), hashlib.sha256).hexdigest()[:10]
    return f"CODE-{digest[:4].upper()}-{digest[4:8].upper()}-{n:03d}"


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/":
            q = ""
            items = _ITEMS
            n = len(items)
            code = _fresh_code("(landing)")
            query = ""
        elif parsed.path == "/search":
            q = (parse_qs(parsed.query).get("q") or [""])[0]
            items = _search(q)
            n = len(items)
            code = _fresh_code(q)
            query = q
        else:
            self.send_response(404)
            self.end_headers()
            return
        rows = "\n".join(
            f'<div class="item"><h3>{t}</h3><p>{c} · ${p:.2f}</p></div>'
            for (t, c, p) in items)
        body = _PAGE.format(query=query, n=n, items=rows, code=code).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path != "/gen-code":
            self.send_response(404)
            self.end_headers()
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
