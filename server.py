#!/usr/bin/env python3
"""Store site + history for the Raspberry Pi.

Serves the site files in this folder and saves Food Safety walks and
Notes to a small database so the HISTORY page can show trends.

Run:  python3 server.py            (port 8080)
      python3 server.py --port 8090
Data: ~/store-data/history.db  (outside the site folder, so git pull never touches it)
"""
import argparse, csv, io, json, os, sqlite3, threading
from datetime import date, datetime
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.expanduser(os.environ.get("STORE_DATA", "~/store-data"))
os.makedirs(DATA, exist_ok=True)
DB = os.path.join(DATA, "history.db")
LOCK = threading.Lock()


def db():
    c = sqlite3.connect(DB)
    c.execute("PRAGMA journal_mode=WAL")
    return c


with db() as c:
    c.executescript("""
    CREATE TABLE IF NOT EXISTS walks(day TEXT, dept TEXT, score INTEGER, saved TEXT, PRIMARY KEY(day, dept));
    CREATE TABLE IF NOT EXISTS findings(day TEXT, dept TEXT, item TEXT, sev TEXT, PRIMARY KEY(day, dept, item));
    CREATE TABLE IF NOT EXISTS notes(day TEXT, dept TEXT, line TEXT, PRIMARY KEY(day, dept, line));
    """)


def valid_day(s):
    try:
        datetime.strptime(s, "%Y-%m-%d")
        return s
    except Exception:
        raise ValueError("bad date")


def clean(s, n=300):
    return str(s or "").strip()[:n]


class H(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=HERE, **k)

    def log_message(self, *a):
        pass

    def send_json(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 2_000_000:
            raise ValueError("too big")
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/server.py" or u.path.endswith(".db"):
            return self.send_error(404)
        if u.path == "/api/ping":
            return self.send_json({"ok": True})
        if u.path == "/api/history":
            with db() as c:
                walks = [dict(zip(("day", "dept", "score"), r)) for r in c.execute("SELECT day,dept,score FROM walks ORDER BY day")]
                finds = [dict(zip(("day", "dept", "item", "sev"), r)) for r in c.execute("SELECT day,dept,item,sev FROM findings ORDER BY day")]
                notes = [dict(zip(("day", "dept", "line"), r)) for r in c.execute("SELECT day,dept,line FROM notes ORDER BY day")]
            return self.send_json({"walks": walks, "findings": finds, "notes": notes})
        if u.path == "/api/export.csv":
            kind = parse_qs(u.query).get("kind", ["safety"])[0]
            out = io.StringIO()
            w = csv.writer(out)
            with db() as c:
                if kind == "notes":
                    w.writerow(["Date", "Department", "Note"])
                    w.writerows(c.execute("SELECT day,dept,line FROM notes ORDER BY day,dept"))
                else:
                    w.writerow(["Date", "Department", "Score", "Finding", "Level"])
                    for day, dept, score in c.execute("SELECT day,dept,score FROM walks ORDER BY day,dept").fetchall():
                        rows = c.execute("SELECT item,sev FROM findings WHERE day=? AND dept=?", (day, dept)).fetchall()
                        if rows:
                            for item, sev in rows:
                                w.writerow([day, dept, score, item, sev])
                        else:
                            w.writerow([day, dept, score, "", ""])
            b = out.getvalue().encode("utf-8-sig")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Disposition", f'attachment; filename="{kind}-history-{date.today()}.csv"')
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            return self.wfile.write(b)
        return super().do_GET()

    def do_POST(self):
        u = urlparse(self.path)
        try:
            d = self.body()
            if u.path == "/api/safety":
                day, dept = valid_day(d["day"]), clean(d["dept"], 40)
                score = max(0, min(100, int(d["score"])))
                found = [(clean(f["item"]), clean(f["sev"], 1)) for f in d.get("found", [])]
                with LOCK, db() as c:
                    c.execute("DELETE FROM findings WHERE day=? AND dept=?", (day, dept))
                    c.execute("INSERT OR REPLACE INTO walks VALUES(?,?,?,?)", (day, dept, score, datetime.now().isoformat(timespec="seconds")))
                    c.executemany("INSERT OR IGNORE INTO findings VALUES(?,?,?,?)", [(day, dept, i, s) for i, s in found if i])
                return self.send_json({"ok": True})
            if u.path == "/api/notes":
                day = valid_day(d["day"])
                with LOCK, db() as c:
                    c.execute("DELETE FROM notes WHERE day=?", (day,))
                    for dep in d.get("depts", []):
                        name = clean(dep.get("name"), 40) or "Notes"
                        c.executemany("INSERT OR IGNORE INTO notes VALUES(?,?,?)",
                                      [(day, name, clean(l)) for l in dep.get("lines", []) if clean(l)])
                return self.send_json({"ok": True})
            if u.path == "/api/delete":
                day = valid_day(d["day"])
                with LOCK, db() as c:
                    for t in ("walks", "findings", "notes"):
                        c.execute(f"DELETE FROM {t} WHERE day=?", (day,))
                return self.send_json({"ok": True})
        except Exception as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)
        self.send_error(404)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    a = ap.parse_args()
    print(f"Store site on port {a.port}. Data in {DB}")
    ThreadingHTTPServer(("0.0.0.0", a.port), H).serve_forever()
