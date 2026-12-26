#!/usr/bin/env python3
"""SawahSweater — a quota-poor maker's personal agent on a Fly.io Sprite.

Stdlib only, no paid model API. Tasks arrive as GitHub Issues through a
Sprites connector (the credential never enters this Sprite); the agent
parses Indonesian/English deadlines and rupiah budgets, serves a daily
brief in a gloriously ugly sweater UI, commits the brief back to the repo
and comments on the source issues — when the connector allows writes.
Until a connector is granted, sync reads the public repo unauthenticated
and says so plainly on every page (no fake connector claims).
"""
import html
import json
import os
import re
import sqlite3
import subprocess
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WIB = timezone(timedelta(hours=7))
REPO = os.environ.get("SAWAH_REPO", "Eday25/sawahsweater")
PORT = int(os.environ.get("PORT", "8080"))
DB_PATH = os.environ.get("SAWAH_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "sawah.db"))
USD_IDR = 18400
CREDIT_USD = 1.00
# Fly published Sprite rates (estimate only; Billing page is truth)
CPU_HR, GB_HR = 0.0385, 0.021875
STARTED = datetime.now(WIB)

MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
MONTHS.update({"mei": 5, "agu": 8, "ags": 8, "okt": 10, "des": 12})


# ---------------------------------------------------------------- parser
def parse_budget(text):
    """Return budget in rupiah (int) or None."""
    t = text.lower().replace(".", "").replace(",", "")
    m = re.search(r"rp\s*(\d+)\s*(rb|ribu|k|jt|juta)?", t)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        return n * {"rb": 1000, "ribu": 1000, "k": 1000, "jt": 1000000, "juta": 1000000}.get(unit, 1)
    m = re.search(r"\$\s*(\d+(?:\.\d+)?)", text)
    if m:
        return int(float(m.group(1)) * USD_IDR)
    m = re.search(r"budget\s*(\d+)\s*(rb|ribu|k|jt|juta)?", t)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        return n * {"rb": 1000, "ribu": 1000, "k": 1000, "jt": 1000000, "juta": 1000000}.get(unit, 1)
    m = re.search(r"\b(\d+)\s*(rb|ribu)\b", t)
    if m:
        return int(m.group(1)) * 1000
    return None


def parse_deadline(text, now=None):
    """Return aware datetime (WIB) or None. Understands besok/lusa/tomorrow,
    '26 des', 'jan 1', ISO dates, and 'jam 19:00' / '19.00' times."""
    now = now or datetime.now(WIB)
    t = " " + text.lower() + " "
    day = None
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", t)
    if m:
        day = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=WIB)
    if day is None:
        for word, delta in [("lusa", 2), ("besok", 1), ("tomorrow", 1),
                            ("hari ini", 0), ("today", 0), ("malam ini", 0), ("tonight", 0)]:
            if word in t:
                day = (now + timedelta(days=delta)).replace(hour=0, minute=0, second=0, microsecond=0)
                break
    if day is None:
        m = re.search(r"\b(\d{1,2})\s+([a-z]{3,9})\b", t) or re.search(r"\b([a-z]{3,9})\s+(\d{1,2})\b", t)
        if m:
            a, b = m.group(1), m.group(2)
            dnum, mon = (int(a), MONTHS.get(b[:3])) if a.isdigit() else (int(b), MONTHS.get(a[:3]))
            if mon:
                day = datetime(now.year, mon, dnum, tzinfo=WIB)
                if day.date() < now.date() - timedelta(days=30):
                    day = day.replace(year=now.year + 1)
    if day is None:
        return None
    hour, minute = 23, 59
    m = re.search(r"(?:jam|pukul|at|@)\s*(\d{1,2})[:.](\d{2})", t) or re.search(r"\b(\d{1,2}):(\d{2})\b", t)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
    return day.replace(hour=hour, minute=minute)


def parse_task(title, body="", now=None):
    text = f"{title}\n{body or ''}"
    return {
        "title": title.strip(),
        "deadline": parse_deadline(text, now),
        "budget_idr": parse_budget(text),
        "priority": bool(re.search(r"penting|urgent|prioritas|!", text.lower())),
    }


def fmt_idr(n):
    return "Rp" + f"{n:,}".replace(",", ".") if n is not None else "—"


def countdown(deadline, now=None):
    if not deadline:
        return "tanpa deadline"
    now = now or datetime.now(WIB)
    secs = int((deadline - now).total_seconds())
    if secs < 0:
        return f"LEWAT {-secs // 3600} jam lalu"
    if secs < 3600:
        return f"{secs // 60} menit lagi"
    if secs < 86400:
        return f"{secs // 3600} jam {secs % 3600 // 60} menit lagi"
    return f"{secs // 86400} hari {secs % 86400 // 3600} jam lagi"


# ---------------------------------------------------------------- storage
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS tasks(
            issue_number INTEGER PRIMARY KEY, title TEXT, url TEXT,
            deadline TEXT, budget_idr INTEGER, priority INTEGER,
            synced_at TEXT, commented INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS audit(
            id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, via TEXT,
            method TEXT, path TEXT, status TEXT);
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
    """)
    return conn


def audit(conn, via, method, path, status):
    conn.execute("INSERT INTO audit(at,via,method,path,status) VALUES(?,?,?,?,?)",
                 (datetime.now(WIB).isoformat(timespec="seconds"), via, method, path, str(status)))
    conn.commit()


def meta_get(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def meta_set(conn, key, value):
    conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=?",
                 (key, value, value))
    conn.commit()


# ---------------------------------------------------------------- connector
def discover_connector():
    """Ask sprite-env which GitHub-ish connector this Sprite may use.
    Returns (gateway_base_url, via_label) or (None, reason)."""
    for query in ("github", "api.github.com"):
        try:
            out = subprocess.run(["sprite-env", "connectors", "find", query],
                                 capture_output=True, text=True, timeout=20)
            data = json.loads(out.stdout or "{}")
        except Exception as exc:  # not on a Sprite / no sprite-env
            return None, f"no sprite-env ({exc.__class__.__name__})"
        for cand in data.get("candidates", []) + data.get("connections", []):
            base = cand.get("gateway_base_url") or cand.get("gateway_url") or cand.get("base_url")
            if base:
                return base.rstrip("/"), f"sprites-connector:{cand.get('provider', query)}"
        if data.get("match") == "available":
            return None, "connector available but not yet granted to this Sprite"
    return None, "no GitHub connector found"


def http_json(method, url, payload=None):
    req = urllib.request.Request(
        url, method=method,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Accept": "application/vnd.github+json",
                 "Content-Type": "application/json",
                 "User-Agent": "SawahSweater/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            body = resp.read().decode()
            return resp.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        return exc.code, {}
    except Exception:
        return 0, {}


def sync():
    """Pull open issues, store tasks, and (connector permitting) commit the
    brief back + comment on issues. Returns a human summary dict."""
    conn = db()
    base, via = discover_connector()
    if base:
        api = base  # gateway prefixes the upstream api.github.com paths
    else:
        api, via = "https://api.github.com", f"public-api-fallback ({via})"
    status, issues = http_json("GET", f"{api}/repos/{REPO}/issues?state=open&per_page=50")
    audit(conn, via, "GET", f"/repos/{REPO}/issues?state=open", status)
    if status != 200 or not isinstance(issues, list):
        meta_set(conn, "last_sync", f"{datetime.now(WIB).isoformat(timespec='seconds')} FAILED {status} via {via}")
        return {"ok": False, "via": via, "status": status, "tasks": 0}
    count = 0
    for issue in issues:
        if "pull_request" in issue:
            continue
        task = parse_task(issue.get("title", ""), issue.get("body") or "")
        conn.execute(
            """INSERT INTO tasks(issue_number,title,url,deadline,budget_idr,priority,synced_at)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(issue_number) DO UPDATE SET title=excluded.title,url=excluded.url,
                 deadline=excluded.deadline,budget_idr=excluded.budget_idr,
                 priority=excluded.priority,synced_at=excluded.synced_at""",
            (issue["number"], task["title"], issue.get("html_url", ""),
             task["deadline"].isoformat() if task["deadline"] else None,
             task["budget_idr"], int(task["priority"]),
             datetime.now(WIB).isoformat(timespec="seconds")))
        count += 1
    conn.commit()
    wrote = []
    if base:  # only claim writes the connector actually performs
        brief = brief_markdown(conn)
        path = f"briefs/{datetime.now(WIB).date().isoformat()}.md"
        st, existing = http_json("GET", f"{api}/repos/{REPO}/contents/{path}")
        audit(conn, via, "GET", f"/repos/{REPO}/contents/{path}", st)
        import base64
        payload = {"message": f"SawahSweater brief {datetime.now(WIB).date().isoformat()}",
                   "content": base64.b64encode(brief.encode()).decode()}
        if st == 200 and isinstance(existing, dict) and existing.get("sha"):
            payload["sha"] = existing["sha"]
        st, _ = http_json("PUT", f"{api}/repos/{REPO}/contents/{path}", payload)
        audit(conn, via, "PUT", f"/repos/{REPO}/contents/{path}", st)
        if st in (200, 201):
            wrote.append(f"committed {path}")
        for row in conn.execute("SELECT * FROM tasks WHERE commented=0").fetchall():
            dl = row["deadline"] or "tanpa deadline"
            st, _ = http_json("POST", f"{api}/repos/{REPO}/issues/{row['issue_number']}/comments",
                              {"body": f"Masuk brief SawahSweater ✅ deadline {dl}, "
                                       f"budget {fmt_idr(row['budget_idr'])}."})
            audit(conn, via, "POST", f"/repos/{REPO}/issues/{row['issue_number']}/comments", st)
            if st == 201:
                conn.execute("UPDATE tasks SET commented=1 WHERE issue_number=?", (row["issue_number"],))
                wrote.append(f"commented #{row['issue_number']}")
        conn.commit()
    meta_set(conn, "last_sync",
             f"{datetime.now(WIB).isoformat(timespec='seconds')} ok via {via}; {count} tasks"
             + (f"; {', '.join(wrote)}" if wrote else ""))
    meta_set(conn, "connector_via", via)
    return {"ok": True, "via": via, "status": status, "tasks": count, "wrote": wrote}


# ---------------------------------------------------------------- brief
def tasks_sorted(conn):
    rows = conn.execute("SELECT * FROM tasks").fetchall()
    return sorted(rows, key=lambda r: (r["deadline"] is None, r["deadline"] or "", -r["priority"]))


def brief_markdown(conn):
    now = datetime.now(WIB)
    lines = [f"# SawahSweater brief — {now.date().isoformat()} (WIB)", ""]
    total = 0
    for r in tasks_sorted(conn):
        dl = datetime.fromisoformat(r["deadline"]) if r["deadline"] else None
        total += r["budget_idr"] or 0
        lines.append(f"- {'⭐ ' if r['priority'] else ''}[#{r['issue_number']}] {r['title']} — "
                     f"{countdown(dl, now)} ({dl.strftime('%d %b %H:%M') if dl else 'tanpa deadline'}), "
                     f"budget {fmt_idr(r['budget_idr'])}")
    lines += ["", f"**Total budget: {fmt_idr(total)}**",
              f"Sync terakhir: {meta_get(conn, 'last_sync', 'belum pernah')}",
              "Agent rule-based di Fly.io Sprite; tidur saat idle = $0 compute."]
    return "\n".join(lines) + "\n"


def cost_estimate(conn):
    """Estimate vs the $1 no-card credit from published rates + active time
    this process has seen. Estimate only — Billing page is the truth."""
    active_hr = max((datetime.now(WIB) - STARTED).total_seconds() / 3600, 0.01)
    spent = active_hr * (0.3 * CPU_HR + 0.5 * GB_HR)  # light load assumption
    manual = meta_get(conn, "billing_used_usd")
    if manual:
        spent = float(manual)
    return spent, max(CREDIT_USD - spent, 0)


# ---------------------------------------------------------------- web UI
CSS = """
body{font-family:ui-rounded,system-ui,sans-serif;margin:0;padding:16px;color:#1d1033;
 background:repeating-linear-gradient(45deg,#ff2e88 0 28px,#ffd23f 28px 56px,#2ec4b6 56px 84px,#7b2ff7 84px 112px)}
body.waras{background:#f6f4ef;color:#222}
.card{max-width:760px;margin:14px auto;background:#fffdf5;border:4px dashed #7b2ff7;border-radius:22px;
 padding:18px 20px;box-shadow:8px 8px 0 #1d1033}
body.waras .card{border:1px solid #ccc;box-shadow:none;background:#fff}
h1{margin:.1em 0;font-size:2rem} .sub{opacity:.8}
.task{border:3px solid #2ec4b6;border-radius:14px;padding:10px 12px;margin:10px 0;background:#fff}
.task.hot{border-color:#ff2e88;background:#fff0f6}
.badge{display:inline-block;background:#ffd23f;border:2px solid #1d1033;border-radius:999px;
 padding:1px 10px;font-weight:700;transform:rotate(-2deg)}
button,.btn{background:#ff2e88;color:#fff;border:3px solid #1d1033;border-radius:999px;
 padding:9px 18px;font-weight:800;cursor:pointer;text-decoration:none;display:inline-block}
.meter{height:26px;border:3px solid #1d1033;border-radius:999px;overflow:hidden;background:#eee}
.meter>div{height:100%;background:repeating-linear-gradient(90deg,#2ec4b6 0 14px,#ffd23f 14px 28px)}
table{width:100%;border-collapse:collapse;font-size:.85rem}td,th{border-bottom:1px solid #ddd;padding:5px;text-align:left}
marquee{font-weight:800;color:#fff;text-shadow:2px 2px 0 #1d1033}
"""


def page(title, body):
    return (f"<!doctype html><html lang='id'><head><meta charset='utf-8'>"
            f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}</title><style>{CSS}</style></head><body>"
            f"<marquee>🧶 SAWAH SWEATER 🧶 hemat kuota 🧶 tidur = $0 🧶 ugly on purpose 🧶</marquee>"
            f"{body}<script>if(localStorage.waras)document.body.classList.add('waras');"
            f"function toggleWaras(){{document.body.classList.toggle('waras');"
            f"localStorage.waras=document.body.classList.contains('waras')?'1':''}}</script>"
            f"</body></html>")


def home(conn):
    now = datetime.now(WIB)
    spent, left = cost_estimate(conn)
    pct = min(left / CREDIT_USD * 100, 100)
    cards = []
    for r in tasks_sorted(conn):
        dl = datetime.fromisoformat(r["deadline"]) if r["deadline"] else None
        hot = dl and dl - now < timedelta(hours=36)
        cards.append(
            f"<div class='task{' hot' if hot else ''}'><span class='badge'>#{r['issue_number']}</span> "
            f"{'⭐' if r['priority'] else ''} <a href='{html.escape(r['url'])}'>{html.escape(r['title'])}</a><br>"
            f"⏰ {countdown(dl, now)} · budget <b>{fmt_idr(r['budget_idr'])}</b></div>")
    via = meta_get(conn, "connector_via", "belum sync")
    body = f"""<div class='card'><h1>🧶 SawahSweater</h1>
    <p class='sub'>Personal agent hemat kuota di Fly.io Sprite. Tugas masuk lewat GitHub Issues
    (<a href='https://github.com/{REPO}'>{REPO}</a>), brief keluar tiap hari. Kuota HP habis, deadline tetap ingat.</p>
    <p>Sync terakhir: <b>{html.escape(meta_get(conn, 'last_sync', 'belum pernah'))}</b><br>
    Jalur data: <b>{html.escape(via)}</b> — token GitHub tidak pernah masuk Sprite ini.</p>
    <form method='post' action='/sync'><button>🔄 Sync sekarang</button>
    <button type='button' onclick='toggleWaras()'>sweater / waras mode</button></form>
    <h2>Brief hari ini</h2>{''.join(cards) or '<p>Belum ada tugas. Buka issue di repo, lalu Sync.</p>'}
    <h2>Sisa napas kredit $1 (estimasi)</h2>
    <div class='meter'><div style='width:{pct:.1f}%'></div></div>
    <p>Terpakai ±${spent:.3f} · sisa ±${left:.3f} dari kredit $1 tanpa kartu.
    Estimasi dari tarif resmi Sprite; halaman Billing Fly.io yang benar.</p>
    <p><a class='btn' href='/brief.md'>brief.md</a> <a class='btn' href='/audit'>audit connector</a>
    <a class='btn' href='/about'>tentang / sleep-wake</a></p></div>"""
    return page("SawahSweater", body)


def audit_page(conn):
    rows = conn.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 100").fetchall()
    trs = "".join(f"<tr><td>{html.escape(r['at'])}</td><td>{html.escape(r['via'])}</td>"
                  f"<td>{html.escape(r['method'])}</td><td>{html.escape(r['path'])}</td>"
                  f"<td>{html.escape(r['status'])}</td></tr>" for r in rows)
    return page("Audit", f"""<div class='card'><h1>Audit panggilan connector</h1>
    <p>Setiap panggilan API tercatat di sini. Kredensial dipegang gateway Sprites —
    tidak ada token di repo, env, atau disk Sprite ini.</p>
    <table><tr><th>waktu WIB</th><th>via</th><th>method</th><th>path</th><th>status</th></tr>{trs}</table>
    <p><a class='btn' href='/'>← brief</a></p></div>""")


def about_page():
    return page("Tentang", """<div class='card'><h1>Tidur = $0, bangun ingat semua</h1>
    <p>SawahSweater tinggal di satu Fly.io Sprite (1 CPU / 1 GB cap). Saat idle Sprite tidur —
    compute $0 — dan bangun saat request berikutnya dengan SQLite (tugas, ledger, audit) utuh
    di disk persisten.</p>
    <p>Agent-nya rule-based (parser Bahasa Indonesia + Inggris), bukan LLM: nol biaya model.
    AI tools membantu membangunnya selama Fly.io Hack-mas, sesuai rules.</p>
    <p>Contoh issue: <code>Besok jam 19:00 submit Hack-mas, budget Rp0, penting!</code></p>
    <p><a class='btn' href='/'>← brief</a></p></div>""")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_body(self, body, ctype="text/html; charset=utf-8", code=200):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        conn = db()
        if self.path in ("/", "/index.html"):
            self.send_body(home(conn))
        elif self.path == "/brief.md":
            self.send_body(brief_markdown(conn), "text/markdown; charset=utf-8")
        elif self.path == "/audit":
            self.send_body(audit_page(conn))
        elif self.path == "/about":
            self.send_body(about_page())
        elif self.path == "/healthz":
            self.send_body(json.dumps({"ok": True, "repo": REPO,
                                       "last_sync": meta_get(conn, "last_sync")}),
                           "application/json")
        else:
            self.send_body("404 — sweater tidak ditemukan 🧶", code=404)

    def do_POST(self):
        if self.path == "/sync":
            result = sync()
            conn = db()
            note = (f"<div class='card'><h1>Sync {'beres ✅' if result['ok'] else 'gagal ❌'}</h1>"
                    f"<p>{result['tasks']} tugas via {html.escape(result['via'])}"
                    f"{'; ' + html.escape(', '.join(result.get('wrote', []))) if result.get('wrote') else ''}</p>"
                    f"<p><a class='btn' href='/'>← lihat brief</a></p></div>")
            self.send_body(page("Sync", note))
        else:
            self.send_body("404", code=404)


if __name__ == "__main__":
    db().close()
    print(f"SawahSweater on :{PORT}, repo {REPO}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
