"""Review UI: per-job page with JD, score, CV editor, "ask AI" box, approve / skip.

Truthfulness: AI edits are validated against your master CV and rejected if they invent anything.
Your own manual edits are allowed (you know your history) but anything not in the master CV is flagged.
"""
from __future__ import annotations

import html
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from flask import Blueprint, Response, abort, jsonify, request, send_file

from . import accounts, addjob, cv as cvmod, matcher, theme
from .config import ROOT
from .db import DB, now
from .llm import LLM

bp = Blueprint("ui", __name__)
E = html.escape


def _cfg() -> dict[str, Any]:
    return accounts.request_cfg()


def _llm(cfg) -> LLM:  # tests monkeypatch this
    return LLM(cfg)


def _load(jid: int):
    cfg = _cfg()
    db = DB(cfg["paths"]["db"])
    job = db.job(jid)
    if not job:
        abort(404)
    return cfg, db, dict(job), db.application_for_job(jid)


def _bullets_in_master(master: dict) -> set[str]:
    return {b.strip() for e in master.get("experience", []) for b in e.get("bullets", [])}


def _json_attr(obj) -> str:
    return json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def cv_preview_html(cv: dict, master: dict) -> str:
    known = _bullets_in_master(master)
    h = [f"<h2>{E(cv.get('name', ''))}</h2><div class=muted>{E(cv.get('headline', ''))}</div>"]
    if cv.get("summary"):
        h.append(f"<h4>Summary</h4><p>{E(cv['summary'])}</p>")
    if cv.get("skills"):
        h.append("<h4>Skills</h4>" + "".join(
            f"<div><b>{E(g.get('group', ''))}:</b> {E(', '.join(g.get('items', [])))}</div>" for g in cv["skills"]))
    h.append("<h4>Experience</h4>")
    for e in cv.get("experience", []):
        h.append(f"<div class=role><b>{E(e.get('title', ''))}</b>, {E(e.get('company', ''))} "
                 f"<span class=muted>{E(e.get('start', ''))} to {E(e.get('end', ''))}</span></div><ul>")
        for b in e.get("bullets", []):
            cls = "" if b.strip() in known else " class=reworded title='Not word-for-word in your master CV'"
            h.append(f"<li{cls}>{E(b)}</li>")
        h.append("</ul>")
    return "".join(h)


SCRIPT = """const JID=__JID__;
function buildCV(){
  const cv=JSON.parse($('#cvdata').textContent);
  cv.headline=$('#f_headline').value.trim();cv.summary=$('#f_summary').value.trim();
  cv.skills=$('#f_skills').value.split('\\n').map(l=>l.trim()).filter(Boolean).map(l=>{
    const i=l.indexOf(':');return i<0?{group:'Skills',items:l.split(',').map(x=>x.trim()).filter(Boolean)}
      :{group:l.slice(0,i).trim(),items:l.slice(i+1).split(',').map(x=>x.trim()).filter(Boolean)}});
  document.querySelectorAll('.bul').forEach((t,i)=>{cv.experience[i].bullets=t.value.split('\\n').map(x=>x.trim()).filter(Boolean)});
  return cv;
}
async function gen(){const j=await go('Tailoring CV and cover letter',()=>api(`/job/${JID}/generate`));if(j)location.reload()}
async function save(){const j=await go('Saving',()=>api(`/job/${JID}/save`,{cv:buildCV(),cover:$('#f_cover').value}));if(j)location.reload()}
async function ai(target){
  const ins=$('#ai_'+target).value.trim();if(!ins){say('Type an instruction first',true);return}
  const j=await go('Asking Claude',()=>api(`/job/${JID}/ai`,{instruction:ins,target:target,cv:buildCV(),cover:$('#f_cover').value}));
  if(j)location.reload()
}
async function approve(){if(!confirm('Approve this CV and cover letter for applying?'))return;
  const j=await go('Approving',()=>api(`/job/${JID}/approve`));if(j)location.reload()}
async function skip(){if(!confirm('Skip this job?'))return;const j=await go('Skipping',()=>api(`/job/${JID}/skip`));if(j)location.href='/'}
async function applyHere(){const j=await go('Opening the application on this PC',()=>api(`/job/${JID}/apply`));if(j)say(j.message)}
function tab(n){['cv','cover','prev'].forEach(x=>{$('#t_'+x).classList.toggle('hide',x!==n);$('#tb_'+x).setAttribute('aria-selected',x===n)})}"""

LABELS = ("Tailor CV", "Review and edit", "Approve")


def _steps(current: int) -> str:
    """current: 0 tailor, 1 review, 2 approved (all done)."""
    out = []
    for i, lab in enumerate(LABELS):
        done = i < current or current == 2
        cur = i == current and current < 2
        out.append(f'<li data-n="{i + 1}" class="{"done" if done else ""}"{" aria-current=step" if cur else ""}>{E(lab)}</li>')
    return f'<ol class="steps" aria-label="Progress">{"".join(out)}</ol>'


def _page(job: dict, state: str, body: str, step: int = 0) -> str:
    try:
        sc = json.loads(job.get("score_note") or "{}")
    except json.JSONDecodeError:
        sc = {}

    def lst(k, cls=""):
        items = sc.get(k) or []
        return "".join(f"<span class='pill {cls}'>{E(str(x))}</span>" for x in items) or "<span class='muted sm'>None</span>"
    if job.get("score") is not None:
        score = (f"<h4 class='sm muted' style='margin:8px 0 4px'>Strengths</h4>{lst('reasons_for', 'good')}"
                 f"<h4 class='sm muted' style='margin:8px 0 4px'>Gaps</h4>{lst('gaps', 'bad')}"
                 f"<h4 class='sm muted' style='margin:8px 0 4px'>Red flags</h4>{lst('red_flags', 'bad')}")
    else:
        score = "<p class='muted'>This job has not been scored.</p>"
    kws = "".join(f"<span class='pill'>{E(str(x))}</span>" for x in (sc.get("must_have_keywords") or []))
    url = job.get("url") or ""
    # only real http(s) links are clickable: a javascript: or data: URL in a stored job must never become a live link
    link = (f'<a class="btn sec" href="{E(url, quote=True)}" target="_blank" rel="noopener noreferrer">Open posting'
            '<span class="sr"> (opens in a new tab)</span></a>' if re.match(r"https?://", url)
            else '<span class="sm muted">No link saved for this job</span>')
    page_body = f"""<p style="margin:0 0 8px"><a href="/">&larr; Back to queue</a></p>
<div class="head"><div><h1>{E(job['title'])}</h1><p class="sub">{E(job['company'])} &middot; {E(job['location'] or 'Location not stated')} &middot; {E(job.get('salary') or 'Salary not stated')}</p></div>
<div>{theme.score_badge(job.get('score'))} <span class="badge">{E(state)}</span></div></div>
{_steps(step)}
<div id="msg" role="status" aria-live="polite"></div>
<div class="split">
<section aria-label="About this job">
 <div class="card"><h3>Job</h3><div class="row">{link}</div>
  <div>{kws}</div><p class="sm muted">Eligibility: {E(job.get('eligibility_note') or 'not checked')}</p></div>
 <div class="card"><h3>Why this score</h3>{score}</div>
 <div class="card"><h3>Description</h3><div class="jd" tabindex="0" role="region" aria-label="Job description">{E((job.get('description') or '')[:9000])}</div></div>
</section>
<section aria-label="Your CV for this job">{body}</section>
</div>"""
    return theme.page(job["title"], page_body, script=SCRIPT.replace("__JID__", str(job["id"])), wide=True)


@bp.get("/job/<int:jid>")
def job_page(jid: int):
    cfg, db, job, app = _load(jid)
    if not app or not app["cv_json"]:
        body = ("<div class=card><h3>No tailored CV yet</h3><p class=muted>Claude rewrites your master CV for this job without inventing "
                "anything, and drafts a cover letter. You can then edit it, ask for changes, and approve.</p>"
                "<div class=row><button onclick='gen()'>Generate tailored CV</button>"
                "<button class='red' onclick='skip()'>Skip job</button></div></div>")
        return _page(job, job["status"], body, 0)

    master = cvmod.load_cv(cfg["paths"]["cv_data"])
    cv = json.loads(app["cv_json"])
    problems = cvmod.validate_tailored(master, cv)
    approved = app["status"] in ("approved", "submitted")
    warn = ("<div class='notice' role='alert'><b>Check before approving</b>: these are not in your master CV.<ul>" +
            "".join(f"<li>{E(p)}</li>" for p in problems) + "</ul></div>") if problems else \
        "<p class='sm ok' style='margin:0 0 8px'>All roles, dates, numbers and skills match your master CV.</p>"
    roles = "".join(
        f"<div class=role><label for='b_{i}'><b>{E(e.get('title', ''))}</b>, {E(e.get('company', ''))} "
        f"<span class=muted>{E(e.get('start', ''))} to {E(e.get('end', ''))}</span></label>"
        f"<textarea id='b_{i}' class=bul rows=6>{E(chr(10).join(e.get('bullets', [])))}</textarea></div>"
        for i, e in enumerate(cv.get("experience", [])))
    skills = "\n".join(f"{g.get('group', '')}: {', '.join(g.get('items', []))}" for g in cv.get("skills", []))
    ai_log = json.loads(app["ai_log"] or "[]")
    log_html = ("<h4 class='sm muted'>Recent AI changes</h4>" + "".join(f"<div class='sm muted'>&bull; {E(x)}</div>" for x in ai_log[-6:])) if ai_log else ""
    if app["status"] == "approved":
        apply_ui = ("<button onclick='applyHere()'>Fill the application on this PC</button>" if _is_local_request() else
                    "<span class='sm muted'>To apply, use the PC where this app runs.</span>")
    else:
        apply_ui = "<span class='badge'>Submitted</span>"
    actions = (f"<div class=row><span class='badge good'>Approved</span> {apply_ui}</div>"
               "<p class='hint' style='margin:0 0 8px'>This opens the application form in a browser and a terminal window on this PC. "
               "Check every field, click Submit yourself, then answer the question in the terminal.</p>"
               "<div class=row><a class='btn sec' href='/job/%d/cv.docx'>Download .docx</a>"
               "<button class=sec onclick='save()'>Save edits (needs re-approval)</button></div>" % jid
               if approved else
               "<div class=row><button onclick='approve()'>Approve for applying</button><button class=sec onclick='save()'>Save edits</button>"
               "<a class='btn sec' href='/job/%d/cv.docx'>Download .docx</a><button class='red' onclick='skip()'>Skip job</button></div>" % jid)
    body = f"""<div class=card>{warn}{actions}
<div class=tabs role=tablist aria-label="CV sections">
<button id=tb_cv role=tab aria-selected=true aria-controls=t_cv onclick="tab('cv')">CV editor</button>
<button id=tb_cover role=tab aria-selected=false aria-controls=t_cover onclick="tab('cover')">Cover letter</button>
<button id=tb_prev role=tab aria-selected=false aria-controls=t_prev onclick="tab('prev')">Preview</button></div>
<script id=cvdata type="application/json">{_json_attr(cv)}</script>
<div id=t_cv role=tabpanel aria-labelledby=tb_cv><label for=f_headline>Headline</label><input type=text id=f_headline value="{E(cv.get('headline', ''), quote=True)}">
<label for=f_summary>Summary</label><textarea id=f_summary rows=4>{E(cv.get('summary', ''))}</textarea>
<label for=f_skills>Skills</label><textarea id=f_skills rows=5 aria-describedby=sk-h>{E(skills)}</textarea><p class=hint id=sk-h>One group per line: Group: item, item</p>
<h4 style="margin:16px 0 0">Experience</h4><p class=hint>One bullet per line. Titles, companies and dates are locked to your master CV.</p>{roles}
<label for=ai_cv>Ask Claude to change the CV</label><textarea id=ai_cv rows=2 placeholder="e.g. Lead with payments work, shorten to 1.5 pages"></textarea>
<div class=row><button class=sec onclick="ai('cv')">Apply instruction to CV</button></div></div>
<div id=t_cover class=hide role=tabpanel aria-labelledby=tb_cover><label for=f_cover>Cover letter</label><textarea id=f_cover rows=16>{E(app['cover_text'] or '')}</textarea>
<label for=ai_cover>Ask Claude to change the letter</label><textarea id=ai_cover rows=2 placeholder="e.g. Shorter, more direct opening"></textarea>
<div class=row><button class=sec onclick="ai('cover')">Apply instruction to letter</button></div></div>
<div id=t_prev class=hide role=tabpanel aria-labelledby=tb_prev>{cv_preview_html(cv, master)}<p class='sm muted'>Highlighted lines were re-worded and are not word-for-word from your master CV.</p></div>
{log_html}</div>"""
    return _page(job, app["status"], body, 2 if approved else 1)


LIMITS = {"title": 200, "company": 120, "location": 120, "description": 20000}


@bp.get("/jobs/add")
def add_job_page():
    body = """<p style="margin:0 0 8px"><a href="/">&larr; Back to queue</a></p><h1>Add a job</h1>
<p class="sub">Found a role the daily search missed? Add it here and it is scored and ready for CV tailoring like any other job.</p>
<div class="card"><label for="a_url">Job link (optional)</label><input id="a_url" type="url" inputmode="url" autocomplete="off" placeholder="https://">
<p class="hint">Public job pages are read automatically. LinkedIn does not allow that, so for a LinkedIn job paste the details below and keep the link here.</p>
<div class="grid"><div><label for="a_title">Job title</label><input id="a_title" maxlength="200"></div>
<div><label for="a_company">Company</label><input id="a_company" maxlength="120"></div>
<div><label for="a_loc">Location</label><input id="a_loc" maxlength="120"></div></div>
<label for="a_desc">Job description</label><textarea id="a_desc" rows="10" aria-describedby="d-h"></textarea>
<p class="hint" id="d-h">Leave title, company and description empty to read them from the link. Anything you type overrides what is found.</p>
<div class="row"><button onclick="addJob()">Add and score</button><a class="btn sec" href="/">Cancel</a></div>
<div id="msg" role="status" aria-live="polite"></div></div>"""
    js = """async function addJob(){const p={url:$('#a_url').value,title:$('#a_title').value,company:$('#a_company').value,location:$('#a_loc').value,description:$('#a_desc').value};
const j=await go('Adding and scoring, this can take 20 seconds',()=>api('/jobs/add',p));if(!j)return;
if(j.warning){say(j.warning,true);setTimeout(()=>{location='/job/'+j.id},2500)}else{location='/job/'+j.id}}"""
    return theme.page("Add a job", body, script=js)


@bp.post("/jobs/add")
def add_job():
    cfg = _cfg()
    d = request.get_json(force=True, silent=True) or {}
    url = str(d.get("url") or "").strip()
    f = {k: str(d.get(k) or "").strip()[:n] for k, n in LIMITS.items()}
    extra: dict[str, str] = {}
    partial = False
    try:
        if url:
            url = addjob.normalise_url(url)
        if url and not f["description"]:
            got = addjob.parse_job(addjob.fetch_page(url), url)       # LinkedIn and non-public hosts raise AddJobError here
            for k, n in LIMITS.items():
                f[k] = f[k] or str(got.get(k) or "").strip()[:n]
            extra = {"salary": str(got.get("salary") or "")[:80], "posted_at": str(got.get("posted_at") or "")[:40]}
            partial = not got["structured"]
    except addjob.AddJobError as e:
        return jsonify({"error": str(e)}), 400
    missing = [k for k in ("title", "company") if not f[k]] + (["description"] if len(f["description"]) < 40 else [])
    if missing:
        return jsonify({"error": "Please fill in: " + ", ".join(missing) + (
            ". The page had no structured job data, so type or paste what is missing." if partial else ".")}), 400
    if not Path(cfg["paths"]["cv_data"]).exists():
        return jsonify({"error": "Import your CV in Settings first, so the job can be scored against it."}), 400

    db = DB(cfg["paths"]["db"])
    uid = addjob.job_uid(url, f["title"], f["company"])
    row = db.conn.execute("SELECT id, status FROM jobs WHERE uid=? OR (?!='' AND (url=? OR apply_url=?))", (uid, url, url, url)).fetchone()
    if row:                                   # already known (scraped earlier or added before): make sure it is visible
        if row["status"] in ("new", "rejected_filter"):
            db.set_job(row["id"], status="queued")
        return jsonify({"ok": True, "id": row["id"], "existing": True})
    jid, _ = db.upsert_job({"uid": uid, "source": "manual", "url": url, **f, **extra})
    warning = ""
    try:
        res = matcher.score_job(dict(db.job(jid)), cvmod.load_cv(cfg["paths"]["cv_data"]), _llm(cfg))
        note = json.dumps({k: res.get(k) for k in ("reasons_for", "gaps", "must_have_keywords", "red_flags")})
        db.set_job(jid, score=int(res.get("score", 0)), score_note=note, status="queued", eligible=None, eligibility_note="Added manually")
    except Exception as e:
        db.set_job(jid, status="queued", eligible=None, eligibility_note="Added manually")
        warning = f"The job was added but could not be scored ({e}). You can still tailor a CV for it."
    if partial:
        warning = (warning + " " if warning else "") + "Details were read from a page without structured job data: check the description."
    return jsonify({"ok": True, "id": jid, **({"warning": warning} if warning else {})})


@bp.post("/job/<int:jid>/generate")
def generate(jid: int):
    cfg, db, job, app = _load(jid)
    llm = _llm(cfg)
    master = cvmod.load_cv(cfg["paths"]["cv_data"])
    t = cvmod.tailor(master, job, cvmod.keywords_from_job(job), llm)
    notes = t.pop("changes", [])
    cover = cvmod.cover_letter(t, job, llm, cfg["candidate"])
    if app:
        db.set_application(app["id"], cv_json=json.dumps(t, ensure_ascii=False), cover_text=cover, ai_log=json.dumps(notes))
    else:
        aid = db.create_application(jid, "", "")
        db.set_application(aid, cv_json=json.dumps(t, ensure_ascii=False), cover_text=cover, ai_log=json.dumps(notes))
    return jsonify({"ok": True})


@bp.post("/job/<int:jid>/save")
def save(jid: int):
    cfg, db, job, app = _load(jid)
    if not app:
        abort(400)
    d = request.get_json(force=True)
    master = cvmod.load_cv(cfg["paths"]["cv_data"])
    cv = d.get("cv") or {}
    # locked fields: identity, roles, dates and titles always come from the stored version
    stored = json.loads(app["cv_json"])
    for i, e in enumerate(cv.get("experience", [])):
        if i < len(stored["experience"]):
            for k in ("company", "title", "start", "end", "location"):
                e[k] = stored["experience"][i].get(k, "")
    for k in ("name", "contact", "education", "certifications", "projects"):
        if k in stored:
            cv[k] = stored[k]
    # editing resets approval
    status = "prepared" if app["status"] == "approved" else app["status"]
    db.set_application(app["id"], cv_json=json.dumps(cv, ensure_ascii=False), cover_text=d.get("cover", ""), status=status)
    if job["status"] == "approved":
        db.set_job(jid, status="prepared")
    return jsonify({"ok": True, "problems": cvmod.validate_tailored(master, cv)})


@bp.post("/job/<int:jid>/ai")
def ai_edit(jid: int):
    cfg, db, job, app = _load(jid)
    if not app:
        abort(400)
    d = request.get_json(force=True)
    ins = (d.get("instruction") or "").strip()
    if not ins:
        return jsonify({"error": "empty instruction"}), 400
    llm = _llm(cfg)
    master = cvmod.load_cv(cfg["paths"]["cv_data"])
    log = json.loads(app["ai_log"] or "[]")
    if d.get("target") == "cover":
        cv = json.loads(app["cv_json"])
        new = cvmod.revise_cover(cv, d.get("cover") or app["cover_text"], ins, job, llm)
        log.append(f"Letter: {ins}")
        db.set_application(app["id"], cover_text=new, ai_log=json.dumps(log[-20:]))
        return jsonify({"ok": True})
    current = d.get("cv") or json.loads(app["cv_json"])
    out, problems, notes = cvmod.revise(master, current, ins, job, llm)
    if out is None:
        return jsonify({"error": "Claude's change was rejected because it would add facts not in your master CV: "
                                 + "; ".join(problems[:4]) + ". Add the fact to your master CV first, or edit by hand."}), 422
    stored = json.loads(app["cv_json"])
    for k in ("name", "contact", "education", "certifications"):
        if k in stored:
            out[k] = stored[k]
    log.append(f"CV: {ins}" + (f" -> {'; '.join(notes[:2])}" if notes else ""))
    db.set_application(app["id"], cv_json=json.dumps(out, ensure_ascii=False), ai_log=json.dumps(log[-20:]),
                       status="prepared" if app["status"] == "approved" else app["status"])
    return jsonify({"ok": True})


@bp.post("/job/<int:jid>/approve")
def approve(jid: int):
    cfg, db, job, app = _load(jid)
    if not app or not app["cv_json"]:
        abort(400)
    cv = json.loads(app["cv_json"])
    outdir = cvmod.output_dir_for(cfg, job)
    docx = cvmod.render_docx(cv, str(outdir / "cv.docx"))
    pdf = cvmod.to_pdf(docx)
    cover_path = outdir / "cover_letter.txt"
    cover_path.write_text(app["cover_text"] or "")
    db.set_application(app["id"], status="approved", cv_path=pdf or docx, cover_path=str(cover_path))
    db.set_job(jid, status="approved")
    return jsonify({"ok": True})


_apply_procs: dict[tuple[str, int], subprocess.Popen] = {}
_PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "forwarded", "x-real-ip", "cf-connecting-ip",
                  "cf-ray", "true-client-ip", "x-original-host")


def _can_open_console() -> bool:
    return os.name == "nt"


def _is_local_request() -> bool:
    """True only for someone using the app directly on this PC at 127.0.0.1/localhost.

    Tunnels (Cloudflare, ngrok, ...) connect from this machine too, so the socket address alone proves nothing: also require a local
    Host header and no proxy headers. Launching a browser on this PC must never be possible for a remote visitor."""
    raw = (request.host or "").lower()
    if raw.startswith("[") and "]" in raw:          # [::1]:8010
        host = raw[1:raw.index("]")]
    else:                                           # localhost:8010 or 127.0.0.1:8010
        host = raw.rsplit(":", 1)[0] if ":" in raw else raw
    return (request.remote_addr in ("127.0.0.1", "::1") and host in ("127.0.0.1", "localhost", "::1")
            and not any(h in request.headers for h in _PROXY_HEADERS))


@bp.post("/job/<int:jid>/apply")
def apply_here(jid: int):
    """Open the pre-filled application on this PC: a new console window runs `jobagent apply <id>` (it asks questions)."""
    if not _is_local_request():
        return jsonify({"error": "Applying only works from the PC that runs the app, not through the tunnel."}), 403
    if not _can_open_console():
        return jsonify({"error": "This button is only supported on Windows. Run the apply command in a terminal."}), 501
    cfg, db, job, app = _load(jid)
    if not app or app["status"] != "approved":
        return jsonify({"error": "Approve the CV and cover letter first."}), 400
    u = accounts.current_user()
    who = u["username"] if u else ""
    key = (who, jid)
    old = _apply_procs.get(key)
    if old and old.poll() is None:
        return jsonify({"error": "An application window for this job is already open on your PC."}), 409
    cmd = [sys.executable, "-m", "jobagent"] + (["--user", who] if who else []) + ["apply", str(jid)]
    _apply_procs[key] = subprocess.Popen(cmd, cwd=str(ROOT), creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    return jsonify({"ok": True, "message": "Opened a terminal window and the browser on this PC. Finish there: check the form, "
                    "click Submit yourself, then answer the question in the terminal."})


@bp.post("/job/<int:jid>/skip")
def skip(jid: int):
    cfg, db, job, app = _load(jid)
    db.set_job(jid, status="skipped")
    return jsonify({"ok": True})


@bp.get("/job/<int:jid>/cv.docx")
def cv_docx(jid: int):
    cfg, db, job, app = _load(jid)
    if not app or not app["cv_json"]:
        abort(404)
    p = cvmod.output_dir_for(cfg, job) / "preview_cv.docx"
    cvmod.render_docx(json.loads(app["cv_json"]), str(p))
    return send_file(p, as_attachment=True, download_name=f"CV-{cvmod.slug(job['company'])}.docx")
