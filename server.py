"""Bazaar run helper: local web app that follows your run from the game's log.

  python server.py        then open http://127.0.0.1:8765

Reads only: the game's Player.log / Player-prev.log. Writes only: data/history.json (your finished runs).
"""
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
WEB = os.path.join(ROOT, "web")
GAME_DIR = os.path.join(os.path.expanduser("~"), "AppData", "LocalLow", "Tempo Storm", "The Bazaar")
LOGS = [os.path.join(GAME_DIR, "Player-prev.log"), os.path.join(GAME_DIR, "Player.log")]
HISTORY = os.path.join(DATA, "history.json")
PORT = int(os.environ.get("PORT") or 8765)
HERO_ALIAS = {"Hero8": "The Dragons"}

RE_TS = re.compile(r"^\[(\d\d:\d\d:\d\d)\.\d+\] ")
RE_HERO = re.compile(r"Changing EHero to (\w+)")
RE_BUY = re.compile(r"Card Purchased: InstanceId: (\w{3})_(\S+) - TemplateId(\S+) - Target:(\w+?)_(\d+) - Section(\w+)")
RE_UP = re.compile(r"Upgraded Card (itm_\S+) Tier from: \w+ to: (\w+)")
RE_TRANS = re.compile(r"Transformed: (\S+) into: (itm_\S+)")
RE_SOLD = re.compile(r"Sold Card (itm_\S+) for (\d+) gold")
RE_STATE = re.compile(r"State changed from \[\w+\] to \[(\w+)\]")

_lock = threading.Lock()
_cache = {}  # path -> (size, mtime, runs)


def parse_log(path):
    """Return the runs found in one log file, oldest first."""
    runs, run, hero, ts = [], None, None, ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for seq, line in enumerate(f):
                m = RE_TS.match(line)
                if m:
                    ts = m.group(1)
                if "Changing EHero" in line:
                    m = RE_HERO.search(line)
                    if m:
                        hero = HERO_ALIAS.get(m.group(1), m.group(1))
                        if run and run["state"] == "active" and not run["pvp"]:
                            run["hero"] = hero
                elif "Starting new run" in line:
                    if run and run["state"] == "active":
                        run["state"] = "abandoned"
                    run = {"key": None, "hero": hero, "started": ts, "state": "active", "pvp": 0,
                           "items": [], "level": 1, "encounter": None, "appState": None, "gold_sold": 0}
                    runs.append(run)
                elif run is None:
                    continue
                elif "Card Purchased" in line:
                    m = RE_BUY.search(line)
                    if not m:
                        continue
                    kind, inst, tpl, _, socket, section = m.groups()
                    if kind == "itm":
                        if not run["key"]:
                            run["key"] = inst
                        known = next((i for i in run["items"] if i["inst"] == "itm_" + inst), None)
                        if known:  # the game logs the line again when an item moves between stash and board
                            known.update(tpl=tpl, section=section, socket=int(socket), sold=False, seq=seq)
                        else:
                            run["items"].append({"inst": "itm_" + inst, "tpl": tpl, "section": section,
                                                 "socket": int(socket), "sold": False, "seq": seq})
                    elif section == "Opponent":
                        run["encounter"] = tpl
                elif "Transformed:" in line:
                    # the item becomes a new instance; what it turned into is not logged
                    for old, new in RE_TRANS.findall(line):
                        for it in run["items"]:
                            if it["inst"] in (old, "itm_" + old):
                                it.update(inst=new, changed=True, seq=seq)
                elif "Upgraded Card" in line:
                    m = RE_UP.search(line)
                    if m:
                        for it in run["items"]:
                            if it["inst"] == m.group(1):
                                it["tier"] = m.group(2)
                elif "Sold Card" in line:
                    m = RE_SOLD.search(line)
                    if m:
                        for it in run["items"]:
                            if it["inst"] == m.group(1):
                                it["sold"] = True
                elif "State changed" in line:
                    m = RE_STATE.search(line)
                    if not m:
                        continue
                    st = m.group(1)
                    run["appState"] = st
                    if st == "LevelUpState":
                        run["level"] += 1
                    if st == "PVPCombatState":
                        run["pvp"] += 1
                    elif st == "EndRunVictoryState":
                        run["state"] = "victory"
                    elif st == "EndRunDefeatState":
                        run["state"] = "defeat"
    except OSError:
        return []
    for r in runs:
        if not r["key"]:
            r["key"] = "t" + r["started"].replace(":", "")
    return runs


def runs_of(path):
    try:
        st = os.stat(path)
        with open(path, "rb") as f:  # the directory entry can lag while the game writes
            size = f.seek(0, 2)
    except OSError:
        return [], None
    hit = _cache.get(path)
    if hit and hit[0] == size and hit[1] == st.st_mtime:
        return hit[2], st.st_mtime
    runs = parse_log(path)
    _cache[path] = (size, st.st_mtime, runs)
    return runs, st.st_mtime


def load_history():
    try:
        with open(HISTORY, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"runs": {}}


def scan():
    """Read both logs, remember finished runs, return (current run, all runs of history)."""
    with _lock:
        hist = load_history()
        changed, current, found = False, None, False
        for path in LOGS:
            runs, mtime = runs_of(path)
            if mtime is None:
                continue
            found = True
            for r in runs:
                if r["state"] in ("victory", "defeat") and r["key"] not in hist["runs"]:
                    hist["runs"][r["key"]] = {
                        "key": r["key"], "hero": r["hero"], "state": r["state"], "days": r["pvp"],
                        "date": time.strftime("%Y-%m-%d", time.localtime(mtime)), "started": r["started"],
                        "items": sorted({i["tpl"] for i in r["items"]}),
                        "final": sorted({i["tpl"] for i in r["items"] if not i["sold"]}),
                    }
                    changed = True
            if runs:
                current = dict(runs[-1], source=os.path.basename(path))
        if changed:
            os.makedirs(DATA, exist_ok=True)
            tmp = HISTORY + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(hist, f, indent=1)
            os.replace(tmp, HISTORY)
        return current, hist, found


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
        path = self.path.split("?")[0]
        if path in STATIC:
            fp, ctype = STATIC[path]
            try:
                with open(fp, "rb") as f:
                    return self.send(200, f.read(), ctype)
            except OSError:
                return self.send(404, b'{"error":"missing file - run build_data.py first"}')
        if path == "/api/run":
            run, _, found = scan()
            return self.send(200, json.dumps({"run": run, "logFound": found}).encode())
        if path == "/api/history":
            _, hist, _ = scan()
            runs = sorted(hist["runs"].values(), key=lambda r: (r["date"], r["started"]), reverse=True)
            return self.send(200, json.dumps({"runs": runs}).encode())
        self.send(404, b'{"error":"not found"}')

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    if not os.path.exists(os.path.join(DATA, "cards.json")):
        sys.exit("data/cards.json is missing - run:  python build_data.py")
    print(f"Bazaar run helper on http://127.0.0.1:{PORT}  (Ctrl+C to stop)")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
