"""Login, roles, settings and user admin for multi-user mode.

Active only once at least one account exists (see users.account_mode). Then:
  * every route except /healthz and /login needs a session (browser) or a per-user bearer token (/api/*)
  * every mutating browser request must carry X-Requested-With: jobagent (CSRF)
  * data is isolated per person: each user's config, CV and SQLite DB live in their own workspace folder
"""
from __future__ import annotations

import html
import json
import os
import re
import secrets
from datetime import timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml
from flask import Blueprint, Flask, Response, g, has_request_context, jsonify, redirect, request, session

from . import cv as cvmod, theme, users
from .config import workspace_config
from .llm import LLM

bp = Blueprint("accounts", __name__)
E = html.escape


def _llm(cfg) -> LLM:  # tests monkeypatch this
    return LLM(cfg)


def enabled() -> bool:
    return users.account_mode()


def init_app(app: Flask) -> None:
    key = os.environ.get("JOBAGENT_SECRET")
    if not key:
        p = Path(os.environ.get("JOBAGENT_SECRET_FILE") or users.users_db_path().parent / "secret_key")
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.exists():
            p.write_text(secrets.token_hex(32))
        key = p.read_text().strip()
    app.secret_key = key
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=bool(os.environ.get("JOBAGENT_HTTPS")),
                      PERMANENT_SESSION_LIFETIME=timedelta(hours=12), MAX_CONTENT_LENGTH=8 * 1024 * 1024)

    @app.after_request
    def _headers(r: Response):
        r.headers.setdefault("X-Content-Type-Options", "nosniff")
        r.headers.setdefault("X-Frame-Options", "DENY")
        r.headers.setdefault("Referrer-Policy", "no-referrer")
        if enabled():
            r.headers["Cache-Control"] = "no-store"
        return r


# ---------- who is calling, and what may they do ----------
REVIEWER_ALLOWED = (
    ("GET", re.compile(r"^/$")),
    ("GET", re.compile(r"^/job/\d+(/cv\.docx)?$")),
    ("POST", re.compile(r"^/job/\d+/(generate|save|ai|approve|skip)$")),
    ("GET", re.compile(r"^/account$")),
    ("POST", re.compile(r"^/account/password$")),
    ("POST", re.compile(r"^/logout$")),
)


def _allowed(role: str, method: str, path: str) -> bool:
    if role == "admin":
        return True
    if path.startswith("/admin"):
        return False
    if role == "member":
        return True
    m = "GET" if method == "HEAD" else method
    return any(m == am and rx.match(path) for am, rx in REVIEWER_ALLOWED)


def _deny(status: int, msg: str):
    if request.method == "GET" and status == 401:
        return redirect("/login")
    return Response(json.dumps({"error": msg}), status, mimetype="application/json")


def enforce():
    """before_request hook. Returns a response to stop the request, or None to continue."""
    path = request.path
    if path == "/login":
        return None
    if path == "/favicon.ico":          # browsers fetch this unprompted; never bounce it through the login page
        return Response(status=204)
    if path.startswith("/api/"):
        tok = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        u = users.user_by_token(tok)
        if not u or u["disabled"] or u["role"] == "reviewer":
            return Response("unauthorized", 401)
        g.user = u
        return None
    u = users.get(session.get("u"))
    if not u or u["disabled"] or session.get("pv") != users.pw_stamp(u):
        session.clear()
        return _deny(401, "login required")
    g.user = u
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("X-Requested-With") != "jobagent":
        return _deny(403, "missing X-Requested-With")
    if not _allowed(u["role"], request.method, path):
        return _deny(403, "not allowed for your role")
    return None


def current_user():
    return g.get("user") if has_request_context() else None


def current_cfg() -> dict[str, Any] | None:
    """Config for the logged-in person's workspace, or None outside account mode / outside a request."""
    u = current_user()
    if not u:
        return None
    if "cfg" not in g:
        g.cfg = workspace_config(users.workspace_dir(u))
    return g.cfg


def request_cfg() -> dict[str, Any]:
    """The config for this request. In account mode it is always the caller's workspace and never the legacy
    config.yaml, so a code path with no user (e.g. a stray thread) fails closed instead of using someone else's data."""
    c = current_cfg()
    if c is not None:
        return c
    if enabled():
        raise RuntimeError("no signed-in user for this operation")
    from .config import load_config
    return load_config()


nav_html = theme.nav_html


def shell(title: str, body: str, script: str = "", nav: bool = True) -> str:
    return theme.page(title, body, script=script, nav=nav)


# ---------- login / logout / account ----------
def _login_page(err: str = "") -> str:
    # Reuse the token if there is one: a second GET /login (reload, second tab) must not invalidate the form on screen.
    session["lcsrf"] = session.get("lcsrf") or secrets.token_hex(16)
    alert =f'<p class="err" role="alert">{E(err)}</p>' if err else ""
    return shell("Sign in", f"""<div style="max-width:380px;margin:8vh auto 0"><h1 style="display:flex;gap:10px;align-items:center">
{theme.icon('logo', 28)}Job Copilot</h1><p class="sub">Sign in to your job search.</p><div class="card">
<form method="post" action="/login"><input type="hidden" name="csrf" value="{session['lcsrf']}">
<label for="u">Username</label><input id="u" name="username" autocomplete="username" autocapitalize="none" autofocus required>
<label for="p">Password</label><input id="p" name="password" type="password" autocomplete="current-password" required>
{alert}<div class="row"><button type="submit" style="width:100%">Sign in</button></div></form></div></div>""", nav=False)


@bp.get("/login")
def login_form():
    if not enabled():
        return redirect("/")
    return _login_page()


@bp.post("/login")
def login():
    if not enabled():
        return redirect("/")
    if not secrets.compare_digest(request.form.get("csrf", ""), session.get("lcsrf", "x")):
        return _login_page("Session expired, try again."), 400
    u = users.verify(request.form.get("username", ""), request.form.get("password", ""))
    if not u:
        return _login_page("Wrong username or password (or the account is temporarily locked)."), 401
    session.clear()
    session.permanent = True
    session.update(u=u["username"], pv=users.pw_stamp(u))
    return redirect("/")


@bp.post("/logout")
def logout():
    session.clear()
    return jsonify({"ok": True})


@bp.get("/account")
def account():
    u = current_user()
    return shell("Account", f"""<h1>Account</h1><p class="sub">Signed in as <b>{E(u['username'])}</b> &middot; role: {E(u['role'])}</p>
<div class="card" style="max-width:480px"><h3>Change password</h3>
<label for="cur">Current password</label><input id="cur" type="password" autocomplete="current-password">
<label for="new">New password</label><input id="new" type="password" autocomplete="new-password" aria-describedby="pwh">
<p class="hint" id="pwh">At least {users.MIN_PASSWORD} characters. You will be signed out afterwards.</p>
<div class="row"><button onclick="go('Saving',async()=>{{await api('/account/password',{{current:$('#cur').value,new:$('#new').value}});location='/login'}})">Change password</button></div>
<div id="msg" role="status" aria-live="polite"></div></div>""")


@bp.post("/account/password")
def change_password():
    u, d = current_user(), request.get_json(force=True, silent=True) or {}
    if not users.verify(u["username"], str(d.get("current", ""))):
        return jsonify({"error": "Current password is wrong."}), 400
    try:
        users.set_password(u["username"], str(d.get("new", "")))
    except users.UserError as e:
        return jsonify({"error": str(e)}), 400
    session.clear()
    return jsonify({"ok": True})


# ---------- settings ----------
TEXT = {  # key -> (label, max length)
    "candidate.full_name": ("Full name", 120), "candidate.email": ("Email", 120), "candidate.phone": ("Phone", 40),
    "candidate.location": ("Location", 120), "candidate.country": ("Country", 60),
    "candidate.timezone": ("Timezone (e.g. Africa/Lagos)", 60), "candidate.linkedin": ("LinkedIn URL", 200),
    "candidate.github": ("GitHub URL", 200), "candidate.website": ("Website", 200),
    "candidate.work_authorization": ("Work authorisation statement", 400),
    "candidate.requires_sponsorship": ("Requires sponsorship (Yes/No)", 20), "candidate.notice_period": ("Notice period", 60),
    "candidate.salary_expectation_usd": ("Salary expectation (USD)", 60), "candidate.willing_to_relocate": ("Willing to relocate", 20),
    "candidate.years_experience": ("Years of experience", 10),
}
LISTS = {  # key -> (label, slug-only?)
    "search.keywords": ("Job keywords (one per line; any match counts)", False),
    "search.exclude_title_words": ("Exclude titles containing", False),
    "search.greenhouse_boards": ("Greenhouse company slugs", True), "search.lever_boards": ("Lever company slugs", True),
    "search.ashby_boards": ("Ashby company slugs", True),
    "eligibility.allow_phrases": ("Phrases that make a job eligible", False),
    "eligibility.deny_phrases": ("Phrases that rule a job out", False),
}
INTS = {"search.min_posted_days": ("Ignore postings older than (days)", 1, 365),
        "matching.min_score_to_queue": ("Minimum score to queue (0-100)", 0, 100),
        "matching.max_queue_per_day": ("Max jobs queued per day", 1, 100)}
SLUG = re.compile(r"^[A-Za-z0-9_.-]{1,60}$")
URLRE = re.compile(r"^https?://\S{3,190}$")
EMAILRE = re.compile(r"^[^@\s]{1,80}@[^@\s]{1,80}\.[^@\s]{2,20}$")


def _get(cfg: dict, dotted: str):
    a, b = dotted.split(".")
    return (cfg.get(a) or {}).get(b)


def _set(cfg: dict, dotted: str, v) -> None:
    a, b = dotted.split(".")
    cfg.setdefault(a, {})[b] = v


def apply_settings(cfg: dict, p: dict) -> list[str]:
    """Merge whitelisted, validated fields from a form payload into a workspace config. Returns error messages."""
    errs: list[str] = []
    for k, (label, mx) in TEXT.items():
        if k not in p:
            continue
        v = str(p[k]).strip()
        bad = None
        if len(v) > mx:
            bad = f"too long (max {mx})"
        elif k in ("candidate.linkedin", "candidate.github", "candidate.website") and v and not URLRE.match(v):
            bad = "must start with http:// or https://"
        elif k == "candidate.email" and v and not EMAILRE.match(v):
            bad = "not a valid email"
        elif k == "candidate.timezone":
            try:
                ZoneInfo(v)
            except Exception:
                bad = "unknown timezone"
        if bad:
            errs.append(f"{label}: {bad}")
        else:
            _set(cfg, k, v)
    for k, (label, slug) in LISTS.items():
        if k not in p:
            continue
        items = [x.strip() for x in str(p[k]).splitlines() if x.strip()]
        if len(items) > 100 or any(len(x) > 100 for x in items):
            errs.append(f"{label}: at most 100 lines of 100 characters")
        elif slug and not all(SLUG.match(x) for x in items):
            errs.append(f"{label}: letters, digits, . _ - only")
        else:
            _set(cfg, k, items)
    for k, (label, lo, hi) in INTS.items():
        if k not in p:
            continue
        try:
            n = int(str(p[k]).strip())
            if not lo <= n <= hi:
                raise ValueError
            _set(cfg, k, n)
        except ValueError:
            errs.append(f"{label}: whole number from {lo} to {hi}")
    if "standard_answers" in p:
        ans: dict[str, str] = {}
        for line in str(p["standard_answers"]).splitlines():
            if line.strip():
                q, sep, a = line.partition(":")
                if not sep or not q.strip() or len(q) > 120 or len(a) > 300:
                    errs.append(f"Standard answers: use 'Question: answer' per line (bad line: {line[:40]})")
                    break
                ans[q.strip()] = a.strip()
        else:
            if len(ans) > 60:
                errs.append("Standard answers: at most 60")
            else:
                cfg.setdefault("candidate", {})["standard_answers"] = ans
    return errs


def _ws() -> Path:
    return Path(current_cfg()["_workspace"])


def _cv_summary(cfg: dict) -> str:
    p = Path(cfg["paths"]["cv_data"])
    if not p.exists():
        return "<p class=muted>No CV imported yet.</p>"
    cv = json.loads(p.read_text())
    out = [f"<p><b>{E(cv.get('name', ''))}</b> &middot; {E(cv.get('headline', ''))}</p>"]
    for e in cv.get("experience", []):
        out.append(f"<div><b>{E(e.get('title', ''))}</b>, {E(e.get('company', ''))} "
                   f"<span class=muted>{E(e.get('start', ''))} to {E(e.get('end', ''))}</span><ul>"
                   + "".join(f"<li>{E(b)}</li>" for b in e.get("bullets", [])) + "</ul></div>")
    return "".join(out)


def _fid(k: str) -> str:
    return "f_" + k.replace(".", "_")


@bp.get("/settings")
def settings_page():
    cfg = current_cfg()
    ws = _ws()
    cfgy = yaml.safe_load((ws / "config.yaml").read_text()) or {}

    def field(k, label):
        return (f'<div><label for="{_fid(k)}">{E(label)}</label>'
                f'<input id="{_fid(k)}" data-k="{k}" value="{E(str(_get(cfgy, k) or ""), quote=True)}"></div>')
    contact = ("candidate.full_name", "candidate.email", "candidate.phone", "candidate.location", "candidate.country",
               "candidate.timezone", "candidate.linkedin", "candidate.github", "candidate.website")
    answers = [k for k in TEXT if k not in contact]
    ans = "\n".join(f"{q}: {a}" for q, a in ((cfgy.get("candidate") or {}).get("standard_answers") or {}).items())
    lists = "".join(f'<div><label for="{_fid(k)}">{E(lab)}</label><textarea id="{_fid(k)}" data-k="{k}">'
                    f'{E(chr(10).join(_get(cfgy, k) or []))}</textarea></div>' for k, (lab, _) in LISTS.items())
    ints = "".join(field(k, lab) for k, (lab, _, _) in INTS.items())
    has_docx = Path(cfg["paths"]["master_cv_docx"]).exists()
    has_cv = Path(cfg["paths"]["cv_data"]).exists()
    todo = [has_docx, has_cv, bool(_get(cfgy, "candidate.full_name") and _get(cfgy, "candidate.email")),
            bool(_get(cfgy, "search.keywords"))]
    labels = ["Upload CV", "Import CV", "Fill profile", "Add keywords"]
    first = todo.index(False) if False in todo else -1
    steps = "".join(
        f'<li data-n="{i + 1}" class="{"done" if todo[i] else ""}"{" aria-current=step" if i == first else ""}>{E(labels[i])}'
        f'{" (done)" if todo[i] else ""}</li>' for i in range(4))
    body = f"""<div class="head"><div><h1>Settings</h1><p class="sub">Everything the daily search and CV tailoring use.</p></div></div>
<ol class="steps" aria-label="Setup progress">{steps}</ol>
<section class="card" aria-labelledby="h-cv"><h3 id="h-cv">1. Your CV</h3>
<p class="hint">Upload a .docx, then import it. The AI turns it into structured data, and the app only ever tailors from that data,
so check every role, date, number and bullet after importing.</p>
<label for="cvfile">CV file (.docx, up to 6 MB)</label><input type="file" id="cvfile" accept=".docx">
<div class="row"><button class="sec" onclick="upload()">Upload</button>
<button onclick="go('Importing, about 30 seconds',()=>api('/settings/cv/import')).then(j=>{{if(j)location.reload()}})" {'' if has_docx else 'disabled'}>Import CV with AI</button></div>
<details {'open' if has_cv else ''} style="margin-top:12px"><summary style="cursor:pointer;min-height:44px;display:flex;align-items:center;font-weight:600">
Imported CV (check this carefully)</summary>{_cv_summary(cfg)}</details></section>
<section class="card" aria-labelledby="h-prof"><h3 id="h-prof">2. Contact details</h3><div class="grid">{''.join(field(k, TEXT[k][0]) for k in contact)}</div></section>
<section class="card" aria-labelledby="h-ans"><h3 id="h-ans">3. Application answers</h3>
<p class="hint">Used to pre-fill application forms. Anything not here is generated from your CV, and left blank if unsure.</p>
<div class="grid">{''.join(field(k, TEXT[k][0]) for k in answers)}</div>
<label for="f_standard_answers">Standard answers</label><textarea id="f_standard_answers" data-k="standard_answers" rows="4" aria-describedby="sa-h">{E(ans)}</textarea>
<p class="hint" id="sa-h">One per line as "Question: answer".</p></section>
<section class="card" aria-labelledby="h-s"><h3 id="h-s">4. Search and matching</h3><div class="grid">{ints}</div>{lists}</section>
<section class="card" aria-labelledby="h-t"><h3 id="h-t">API token</h3>
<p class="hint">Only for the laptop apply helper (<code>pull-approved</code>). Shown once; a new token revokes the old one.</p>
<div class="row"><button class="sec" onclick="go('Creating',async()=>{{const j=await api('/settings/token');$('#tok').textContent=j.token}})">New API token</button></div><pre id="tok"></pre></section>
<div style="position:sticky;bottom:0;background:var(--bg);padding:12px 0;border-top:1px solid var(--border);display:flex;gap:8px;align-items:center;flex-wrap:wrap">
<button onclick="save()">Save settings</button>
<button class="sec" onclick="go('Starting search',()=>api('/run/search')).then(j=>{{if(j)say('Search started. Refresh the queue in a few minutes.')}})">Run search now</button>
<div id="msg" role="status" aria-live="polite" style="margin:0"></div></div>"""
    js = """function save(){const p={};document.querySelectorAll('[data-k]').forEach(e=>p[e.dataset.k]=e.value);go('Saving',()=>api('/settings',p)).then(j=>{if(j)say('Settings saved.')})}
function upload(){const f=$('#cvfile').files[0];if(!f){say('Choose a .docx file first.',true);return}
const fd=new FormData();fd.append('file',f);go('Uploading',()=>api('/settings/cv',null,fd)).then(j=>{if(j)location.reload()})}"""
    return shell("Settings", body, js)


@bp.post("/settings")
def settings_save():
    ws = _ws()
    cfgy = yaml.safe_load((ws / "config.yaml").read_text()) or {}
    errs = apply_settings(cfgy, request.get_json(force=True, silent=True) or {})
    if errs:
        return jsonify({"error": "; ".join(errs)}), 400
    tmp = ws / "config.yaml.tmp"
    tmp.write_text(yaml.safe_dump(cfgy, sort_keys=False, allow_unicode=True))
    tmp.replace(ws / "config.yaml")
    return jsonify({"ok": True})


@bp.post("/settings/cv")
def settings_cv_upload():
    f = request.files.get("file")
    if not f or not (f.filename or "").lower().endswith(".docx"):
        return jsonify({"error": "Choose a .docx file."}), 400
    data = f.read(6 * 1024 * 1024 + 1)
    if len(data) > 6 * 1024 * 1024 or not data.startswith(b"PK"):
        return jsonify({"error": "That is not a valid .docx (or it is over 6 MB)."}), 400
    (_ws() / "master_cv.docx").write_bytes(data)
    return jsonify({"ok": True})


@bp.post("/settings/cv/import")
def settings_cv_import():
    cfg = current_cfg()
    if not Path(cfg["paths"]["master_cv_docx"]).exists():
        return jsonify({"error": "Upload a .docx first."}), 400
    try:
        cvmod.import_cv(cfg["paths"]["master_cv_docx"], cfg["paths"]["cv_data"], _llm(cfg))
    except Exception as e:
        return jsonify({"error": f"Import failed: {e}"}), 500
    return jsonify({"ok": True})


@bp.post("/settings/token")
def settings_token():
    return jsonify({"token": users.new_api_token(current_user()["username"])})


# ---------- admin ----------
@bp.get("/admin/users")
def admin_users():
    rows = []
    for u in users.list_users():
        nm = E(u["username"], quote=True)
        state = '<span class="badge bad">disabled</span>' if u["disabled"] else '<span class="badge good">active</span>'
        rows.append([f"<b>{E(u['username'])}</b>", f'<span class="badge">{E(u["role"])}</span>', E(u["owner"] or "-"), state,
                     f'<button class="sec" data-u="{nm}" data-d="{0 if u["disabled"] else 1}" onclick="toggle(this)">'
                     f'{"Enable" if u["disabled"] else "Disable"}</button> '
                     f'<button class="sec" data-u="{nm}" onclick="reset(this)">Reset password</button>'])
    tbl = theme.table("Accounts", [("User", ""), ("Role", ""), ("Reviews for", ""), ("State", ""), ("Actions", "")], rows)
    body = f"""<h1>Users</h1><p class="sub">Each person gets their own CV, jobs and settings. Reviewers see only the jobs of the person they work for.</p>
<div id="msg" role="status" aria-live="polite"></div>{tbl}
<section class="card" style="margin-top:24px" aria-labelledby="h-add"><h3 id="h-add">Add a person</h3><div class="grid">
<div><label for="nu">Username</label><input id="nu" autocomplete="off" autocapitalize="none"><p class="hint">Lowercase letters, digits, . _ -</p></div>
<div><label for="np">Temporary password</label><input id="np" type="password" autocomplete="new-password"><p class="hint">At least {users.MIN_PASSWORD} characters. They can change it under Account.</p></div>
<div><label for="nr">Role</label><select id="nr"><option value="member">Member: own CV, jobs and settings</option>
<option value="reviewer">Reviewer: reviews and approves someone's CVs only</option><option value="admin">Admin: also manages users</option></select></div>
<div><label for="no">Reviewer works for</label><input id="no" placeholder="username (reviewers only)" autocapitalize="none"></div></div>
<div class="row"><button onclick="go('Creating',()=>api('/admin/users',{{username:$('#nu').value,password:$('#np').value,role:$('#nr').value,owner:$('#no').value}})).then(j=>{{if(j)location.reload()}})">Create account</button></div></section>"""
    js = """function toggle(b){go('Saving',()=>api('/admin/users/'+encodeURIComponent(b.dataset.u)+'/disable',{disabled:b.dataset.d==='1'})).then(j=>{if(j)location.reload()})}
function reset(b){const p=prompt('New password for '+b.dataset.u+' (min 10 characters)');if(p)go('Saving',()=>api('/admin/users/'+encodeURIComponent(b.dataset.u)+'/password',{password:p}))}"""
    return shell("Users", body, js)


@bp.post("/admin/users")
def admin_create():
    d = request.get_json(force=True, silent=True) or {}
    try:
        users.create_user(str(d.get("username", "")), str(d.get("password", "")), str(d.get("role", "member")), d.get("owner") or None)
    except users.UserError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": True})


@bp.post("/admin/users/<name>/disable")
def admin_disable(name: str):
    dis = bool((request.get_json(force=True, silent=True) or {}).get("disabled"))
    if dis and (name == current_user()["username"] or users.last_admin(name)):
        return jsonify({"error": "You cannot disable yourself or the last admin."}), 400
    users.set_disabled(name, dis)
    return jsonify({"ok": True})


@bp.post("/admin/users/<name>/password")
def admin_password(name: str):
    try:
        users.set_password(name, str((request.get_json(force=True, silent=True) or {}).get("password", "")))
    except users.UserError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": True})
