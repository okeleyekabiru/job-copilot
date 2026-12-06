"""Server mode (Render): scheduler + dashboard + token API. Applying stays on your laptop.

Env: DASHBOARD_USER, DASHBOARD_PASSWORD (basic auth), API_TOKEN (bearer, for `pull`/`push`),
     ANTHROPIC_API_KEY, JOBAGENT_CONFIG, NTFY_TOPIC (optional phone push), SEARCH_HOUR (Lagos time, default 6)
"""
from __future__ import annotations

import hmac
import html
import logging
import os
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Flask, Response, jsonify, request

import json

from . import accounts, cv as cvmod, mailwatch, matcher, search, theme, ui, users
from .config import load_config, workspace_config
from .db import DB
from .llm import LLM

log = logging.getLogger("jobagent.server")
app = Flask(__name__)
accounts.init_app(app)
app.register_blueprint(accounts.bp)
app.register_blueprint(ui.bp)
_lock = threading.Lock()   # one pipeline run at a time (SQLite + API rate limits)


def _cfg():
    return accounts.request_cfg()


def _state_path(cfg) -> Path:
    return Path(cfg["paths"]["db"]).parent / "state.json"


def _state(cfg) -> dict:
    """Per-person run state, persisted so a restart does not repeat today's search."""
    try:
        return json.loads(_state_path(cfg).read_text())
    except (OSError, ValueError):
        return {}


def _set_state(cfg, **kw) -> None:
    st = {**_state(cfg), **kw}
    _state_path(cfg).write_text(json.dumps(st))


def _db(cfg=None) -> DB:
    cfg = cfg or _cfg()
    return DB(cfg["paths"]["db"])


def _ok(a: str, b: str) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())


@app.before_request
def auth():
    if request.path == "/healthz":
        return None
    if accounts.enabled():          # accounts exist: sessions + roles; the local/basic-auth shortcuts are off
        return accounts.enforce()
    # CSRF: browser basic-auth is sent cross-site, so every mutating browser call must carry a custom header
    if request.method == "POST" and not request.path.startswith("/api/") and request.headers.get("X-Requested-With") != "jobagent":
        return Response("missing X-Requested-With", 403)
    if os.environ.get("JOBAGENT_LOCAL"):   # `python -m jobagent ui` binds to 127.0.0.1 only
        return None
    if request.path.startswith("/api/"):
        tok = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if not _ok(tok, os.environ.get("API_TOKEN", "")):
            return Response("unauthorized", 401)
        return None
    a = request.authorization
    if not (a and _ok(a.username or "", os.environ.get("DASHBOARD_USER", "")) and
            _ok(a.password or "", os.environ.get("DASHBOARD_PASSWORD", ""))):
        return Response("login required", 401, {"WWW-Authenticate": 'Basic realm="job-agent"'})
    return None


@app.get("/healthz")
def healthz():
    return "ok"


def _table(rows, cols):
    h = "".join(f"<th>{c}</th>" for c, _ in cols)
    body = "".join("<tr>" + "".join(f"<td>{f(r)}</td>" for _, f in cols) + "</tr>" for r in rows)
    return f"<table><tr>{h}</tr>{body}</table>"


@app.get("/")
def dashboard():
    cfg = _cfg()
    db, st = _db(cfg), _state(cfg)
    e = html.escape
    u = accounts.current_user()
    can_run = not (u and u["role"] == "reviewer")
    q, appr = db.jobs("queued"), db.jobs("approved")
    apps = db.conn.execute(
        "SELECT a.*, j.company, j.title, j.url FROM applications a JOIN jobs j ON j.id=a.job_id ORDER BY a.last_event_at DESC LIMIT 100").fetchall()
    mails = db.conn.execute(
        "SELECT * FROM emails WHERE category NOT IN ('other') ORDER BY received_at DESC LIMIT 30").fetchall()
    applied = db.conn.execute("SELECT count(*) c FROM jobs WHERE status='applied'").fetchone()["c"]

    run_btn = ('<button onclick="go(\'Starting search\',()=>api(\'/run/search\')).then(j=>{if(j)say(\'Search started. Refresh in a few minutes.\')})">'
               f'{theme.icon("search", 18)}Run search now</button>') if can_run else ""
    add_btn = '<a class="btn sec" href="/jobs/add">Add a job</a>' if can_run else ""
    notices = ""
    if accounts.enabled() and not Path(cfg["paths"]["cv_data"]).exists() and can_run:
        notices += ("<div class='notice' role='status'>You have not imported a CV yet. Open <a href='/settings'>Settings</a>, "
                    "upload your .docx and import it, then add your profile and keywords.</div>")
    if st.get("last_error"):
        notices += f"<div class='notice' role='alert'><b>Last run failed:</b> {e(st['last_error'])}</div>"

    queue_empty = theme.empty_state(
        "inbox", "Your queue is empty",
        "New jobs show up here after the daily search. If a search has already run, nothing cleared your minimum score or keywords "
        "yet. You can lower the score or add keywords in Settings." if can_run else "Nothing is waiting for review right now.",
        (f"<div class='row' style='justify-content:center'>{run_btn}{add_btn}<a class='btn sec' href='/settings'>Open settings</a></div>") if can_run else "")
    elig = {1: '<span class="badge good">Eligible</span>', 0: '<span class="badge bad">Not eligible</span>', None: '<span class="badge warn">Check</span>'}
    queue_tbl = theme.table("Review queue", [("Match", ""), ("Role", ""), ("Company", ""), ("Location", ""), ("Eligibility", "")],
        [[theme.score_badge(r["score"]), f"<a class='title' href='/job/{r['id']}'>{e(r['title'][:80])}</a>", e(r["company"][:40]),
          e(r["location"][:40]), elig[r["eligible"]]] for r in q], queue_empty)
    appr_tbl = theme.table("Approved, ready to apply", [("ID", "num"), ("Role", ""), ("Company", ""), ("Match", "")],
        [[str(r["id"]), f"<a class='title' href='/job/{r['id']}'>{e(r['title'][:80])}</a>", e(r["company"][:40]), theme.score_badge(r["score"])] for r in appr],
        "<p class='muted'>Nothing approved yet. Approve a tailored CV from the queue and it appears here.</p>")
    apps_tbl = theme.table("Applications", [("Company", ""), ("Role", ""), ("Status", ""), ("Last event", "")],
        [[e(r["company"][:40]), e(r["title"][:70]), theme.status_badge(r["status"]), e((r["last_event_at"] or "")[:16].replace("T", " "))] for r in apps],
        "<p class='muted'>No applications yet.</p>")
    mail_tbl = theme.table("Recent replies", [("When", ""), ("Type", ""), ("From", ""), ("Summary", ""), ("Action needed", "")],
        [[e((r["received_at"] or "")[:16].replace("T", " ")), theme.status_badge(r["category"] or ""), e((r["sender"] or "")[:40]),
          e(r["summary"] or ""), e(r["action_needed"] or "")] for r in mails],
        "<p class='muted'>No replies yet. Connect Gmail to see interview and assessment emails here.</p>")

    last = e(str(st.get("last_search") or "never"))[:16].replace("T", " ")
    body = f"""<div class="head"><div><h1>Review queue</h1>
<p class="sub">Last search: {last}{" &middot; last mail check: " + e(str(st["last_mail"])[:16].replace("T", " ")) if st.get("last_mail") else ""}</p></div>
<div class="row">{add_btn}{run_btn if q else ""}</div></div>
<div id="msg" role="status" aria-live="polite"></div>{notices}
<div class="stats" role="group" aria-label="Summary">
<div class="stat"><b>{len(q)}</b><span>To review</span></div><div class="stat"><b>{len(appr)}</b><span>Approved</span></div>
<div class="stat"><b>{applied}</b><span>Applied</span></div><div class="stat"><b>{len(mails)}</b><span>Replies</span></div></div>
<h2>To review <span class="count">{len(q)}</span></h2>{queue_tbl}
<h2>Approved, ready to apply <span class="count">{len(appr)}</span></h2>{appr_tbl}
<h2>Applications <span class="count">{len(apps)}</span></h2>{apps_tbl}
<h2>Recent replies <span class="count">{len(mails)}</span></h2>{mail_tbl}"""
    return theme.page("Review queue", body)


# ---------- API for the laptop ----------
@app.get("/api/approved")
def api_approved():
    db = _db()
    rows = db.conn.execute(
        """SELECT j.uid, j.title, j.company, j.location, j.url, j.apply_url, j.description, j.salary, j.score, j.score_note,
                  j.eligible, j.eligibility_note, a.id AS app_id, a.cv_path, a.cover_path
           FROM applications a JOIN jobs j ON j.id=a.job_id WHERE a.status='approved'""").fetchall()
    return jsonify([dict(r) for r in rows])


@app.get("/api/application/<int:app_id>/file/<kind>")
def api_file(app_id: int, kind: str):
    db = _db()
    r = db.conn.execute("SELECT cv_path, cover_path FROM applications WHERE id=?", (app_id,)).fetchone()
    p = r and (r["cv_path"] if kind == "cv" else r["cover_path"] if kind == "cover" else None)
    if not p or not Path(p).exists():
        return jsonify({"error": "not found"}), 404
    from flask import send_file
    return send_file(p, as_attachment=True)


@app.get("/api/queue")
def api_queue():
    db = _db()
    return jsonify([dict(r) for r in db.jobs("queued")])


@app.post("/api/application")
def api_application():
    """Laptop reports an outcome: {uid, status: submitted|skipped, submitted_at?}"""
    d = request.get_json(force=True)
    db = _db()
    r = db.conn.execute("SELECT id FROM jobs WHERE uid=?", (d.get("uid"),)).fetchone()
    if not r:
        return jsonify({"error": "unknown job"}), 404
    jid = r["id"]
    if d.get("status") == "submitted":
        app_row = db.application_for_job(jid)
        aid = app_row["id"] if app_row else db.create_application(jid, d.get("cv_path", ""), "")
        db.set_application(aid, status="submitted", submitted_at=d.get("submitted_at", ""))
        db.set_job(jid, status="applied")
    elif d.get("status") == "skipped":
        db.set_job(jid, status="skipped")
    else:
        return jsonify({"error": "bad status"}), 400
    return jsonify({"ok": True})


# ---------- scheduler ----------
def _tz(cfg) -> ZoneInfo:
    try:
        return ZoneInfo(cfg["candidate"].get("timezone") or "Africa/Lagos")
    except Exception:
        return ZoneInfo("Africa/Lagos")


def run_search(cfg=None):
    cfg = cfg or _cfg()
    with _lock:
        try:
            db, llm = _db(cfg), LLM(cfg)
            s = search.run(cfg, db, llm)
            m = matcher.run(cfg, db, llm, cvmod.load_cv(cfg["paths"]["cv_data"]))
            _set_state(cfg, last_search=datetime.now().isoformat(timespec="minutes"), last_error="")
            n = db.conn.execute("SELECT count(*) c FROM jobs WHERE status='queued'").fetchone()["c"]
            mailwatch.notify("job-agent", f"{m['queued']} new jobs queued ({n} waiting). {s['new']} new postings scanned.")
            log.info("search %s match %s", s, m)
        except Exception as e:
            _set_state(cfg, last_error=f"search: {e}")
            log.exception("search failed")


def run_mail(cfg=None):
    cfg = cfg or _cfg()
    with _lock:
        try:
            db, llm = _db(cfg), LLM(cfg)
            mailwatch.run_once(cfg, db, llm)
            mailwatch.mark_ghosted(db)
            _set_state(cfg, last_mail=datetime.now().isoformat(timespec="minutes"), last_error="")
        except Exception as e:
            _set_state(cfg, last_error=f"mail: {e}")
            log.exception("mail failed")


def _bootstrap_files(cfg):
    """Render secret files are read-only; copy the Gmail token to the writable disk once."""
    tok = Path(cfg["email"]["token_file"])
    src = Path("/etc/secrets/gmail_token.json")
    if not tok.exists() and src.exists():
        tok.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, tok)


def _scheduled():
    """(name, cfg) for everyone whose daily jobs should run. Config is re-read each tick so Settings edits apply."""
    if accounts.enabled():
        for u in users.list_users():
            if u["role"] != "reviewer" and not u["disabled"]:
                try:
                    yield u["username"], workspace_config(users.workspace_dir(u))
                except Exception:
                    log.exception("bad workspace for %s", u["username"])
    else:
        cfg = load_config()
        _bootstrap_files(cfg)
        yield "legacy", cfg


def scheduler_loop():
    hour = int(os.environ.get("SEARCH_HOUR", "6"))
    last_mail: dict[str, float] = {}
    time.sleep(20)
    while True:
        try:
            for name, cfg in _scheduled():
                now = datetime.now(_tz(cfg))
                if not Path(cfg["paths"]["cv_data"]).exists():
                    continue                        # not set up yet: import a CV in Settings first
                if now.hour >= hour and _state(cfg).get("last_search_date") != str(now.date()):
                    # record the attempt first so a failing run is not retried every minute; "Run search now" retries
                    _set_state(cfg, last_search_date=str(now.date()))
                    run_search(cfg)
                poll = cfg["email"].get("poll_every_minutes", 15) * 60
                if Path(cfg["email"]["token_file"]).exists() and time.time() - last_mail.get(name, 0.0) >= poll:
                    last_mail[name] = time.time()
                    run_mail(cfg)
        except Exception:
            log.exception("scheduler tick failed")
        time.sleep(60)


_started = False


def start_scheduler():
    global _started
    if _started or os.environ.get("JOBAGENT_NO_SCHEDULER"):
        return
    _started = True
    threading.Thread(target=scheduler_loop, daemon=True, name="scheduler").start()


@app.post("/run/search")
def manual_search():
    cfg = _cfg()      # resolve the caller's workspace here: the worker thread has no request context
    if not Path(cfg["paths"]["cv_data"]).exists():
        return jsonify({"error": "Import your CV in Settings first."}), 400
    threading.Thread(target=run_search, args=(cfg,), daemon=True).start()
    return jsonify({"ok": True, "message": "search started; refresh in a few minutes"}), 202


if os.environ.get("RENDER") or os.environ.get("JOBAGENT_SERVE"):
    logging.basicConfig(level=logging.INFO)
    start_scheduler()
