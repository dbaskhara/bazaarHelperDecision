"""Bazaar Battle Lab: local static server for the interactive board simulator.

  python server.py        then open http://127.0.0.1:8765
"""
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
WEB = os.path.join(ROOT, "web")
PORT = int(os.environ.get("PORT") or 8765)

STATIC = {
    "/": (os.path.join(WEB, "index.html"), "text/html; charset=utf-8"),
    "/data/cards.json": (os.path.join(DATA, "cards.json"), "application/json"),
    "/data/meta.json": (os.path.join(DATA, "meta.json"), "application/json"),
}


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in STATIC:
            fp, ctype = STATIC[path]
            try:
                with open(fp, "rb") as f:
                    return self.send(200, f.read(), ctype)
            except OSError:
                return self.send(404, b'{"error":"missing file - run build_data.py first"}')
        self.send(404, b'{"error":"not found"}')

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    if not os.path.exists(os.path.join(DATA, "cards.json")):
        sys.exit("data/cards.json is missing - run:  python build_data.py")
    print(f"Bazaar Battle Lab on http://127.0.0.1:{PORT}  (Ctrl+C to stop)")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
