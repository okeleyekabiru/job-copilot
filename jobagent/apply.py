"""Prepare applications and pre-fill ATS forms in a real browser. A human clicks Submit.

Design rules (non-negotiable, also in the README):
* The agent never clicks the final submit button while apply.require_review is true.
* The agent never tries to solve a CAPTCHA; it stops and tells you.
* It never types passwords or creates accounts. Pages that need a login are skipped.
* Anything it is not confident about is left blank and listed for you.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from . import cv as cvmod
from .db import DB, now

log = logging.getLogger("jobagent.apply")

EXTRACT_JS = r"""
() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const labelOf = e => {
    let t = '';
    if (e.id) { const l = document.querySelector(`label[for="${CSS.escape(e.id)}"]`); if (l) t = l.innerText; }
    if (!t && e.getAttribute('aria-label')) t = e.getAttribute('aria-label');
    if (!t && e.getAttribute('aria-labelledby')) {
      t = e.getAttribute('aria-labelledby').split(' ').map(i => (document.getElementById(i)||{}).innerText||'').join(' ');
    }
    if (!t) { const l = e.closest('label'); if (l) t = l.innerText; }
    if (!t) { const g = e.closest('.field, .form-group, [class*="field"], [class*="question"], fieldset');
              if (g) { const l = g.querySelector('label, legend, [class*="label"]'); if (l) t = l.innerText; } }
    return (t || e.placeholder || e.name || '').replace(/\s+/g,' ').trim().slice(0,300);
  };
  const out = []; let n = 0; const radios = {};
  document.querySelectorAll('input, textarea, select').forEach(e => {
    const type = (e.type || e.tagName).toLowerCase();
    if (['hidden','submit','button','image','password','reset'].includes(type)) return;
    if (!vis(e) && type !== 'file') return;
    if (type === 'radio') {
      const k = e.name; radios[k] = radios[k] || {id:'', tag:'radio', type:'radio', label:'', name:k, required:e.required, options:[], els:[]};
      const ol = labelOf(e); radios[k].options.push(ol); radios[k].els.push(e);
      const g = e.closest('fieldset, [role=radiogroup], .field, [class*="question"]');
      if (g && !radios[k].label) { const l = g.querySelector('legend, label, [class*="label"]'); if (l) radios[k].label = l.innerText.replace(/\s+/g,' ').trim().slice(0,300); }
      return;
    }
    const id = 'ja' + (++n); e.setAttribute('data-ja', id);
    const f = {id, tag: e.tagName.toLowerCase(), type, label: labelOf(e), name: e.name || '',
               required: !!e.required || e.getAttribute('aria-required') === 'true', options: [], value: e.value || ''};
    if (e.tagName === 'SELECT') f.options = Array.from(e.options).map(o => o.text.trim()).filter(Boolean).slice(0,60);
    out.push(f);
  });
  Object.values(radios).forEach(r => { const id = 'ja' + (++n); r.els.forEach((e,i) => e.setAttribute('data-ja', id + '_' + i)); r.id = id; delete r.els; out.push(r); });
  return out;
}
"""

MAP_SYSTEM = """You fill out a job application form for the candidate. Use ONLY the candidate profile and CV.
Rules:
- Never invent facts (employers, degrees, years, salary history, visa status). If unknown or unsure -> value null.
- For yes/no, select, radio: return exactly one of the provided options (match text), else null.
- Work authorization: use the profile text honestly. Sponsorship: use profile.requires_sponsorship.
- Demographic/EEO questions: use profile.standard_answers, else choose 'Prefer not to say'/'Decline' style option, else null.
- Free-text 'why us / why this role' questions: 60-120 words, specific to the JD and CV, no flattery, no claims beyond the CV.
- Skip CAPTCHA, password, consent-to-terms checkboxes (leave to the human) -> null.
Return JSON: {"answers": [{"id": "<field id>", "value": "<string or null>", "confidence": 0-1}]}"""


def pick_option(options: list[str], val: str) -> int | None:
    """Index of the option that best matches val: exact, then containment either way, then leading word."""
    v = re.sub(r"\s+", " ", str(val)).strip().lower()
    opts = [re.sub(r"\s+", " ", o).strip().lower() for o in options]
    for test in (
        lambda o: o == v,
        lambda o: o and (v in o or o in v) and len(o) > 1,
        lambda o: o and v.split(" ")[0].strip("(,.") == o.split(" ")[0].strip("(,."),
    ):
        for i, o in enumerate(opts):
            if test(o):
                return i
    return None


def prepare(cfg: dict[str, Any], db: DB, llm, job_id: int) -> int:
    job = dict(db.job(job_id))
    keywords = []
    try:
        keywords = json.loads(job.get("score_note") or "{}").get("must_have_keywords") or []
    except json.JSONDecodeError:
        pass
    built = cvmod.build_for_job(cfg, job, keywords, llm)
    app_id = db.create_application(job_id, built["cv_path"], built["cover_path"])
    db.set_job(job_id, status="prepared")
    log.info("prepared application %s for job %s (%s)", app_id, job_id, job["title"])
    return app_id


def _best_frame(page):
    best, best_n = page.main_frame, -1
    for fr in page.frames:
        try:
            n = fr.evaluate("document.querySelectorAll('input,textarea,select').length")
        except Exception:
            continue
        if n > best_n:
            best, best_n = fr, n
    return best


def _has_captcha(page) -> bool:
    sel = "iframe[src*='recaptcha'], iframe[src*='hcaptcha'], .g-recaptcha, .h-captcha, [data-sitekey], iframe[src*='turnstile']"
    return any(fr.query_selector(sel) for fr in page.frames)


def _needs_login(page) -> bool:
    return bool(page.query_selector("input[type=password]")) and not page.query_selector("input[type=file]")


_SUBMIT_NAME = re.compile(r"^\s*(submit|send|apply)\b", re.I)
_SHOW_JS = """el => { el.scrollIntoView({block: 'center', inline: 'nearest'});
  el.style.outline = '4px solid #f97316'; el.style.outlineOffset = '3px'; }"""


def reveal_submit(page) -> bool:
    """Scroll the form's Submit button into view and outline it in orange so the human can find it. It NEVER clicks.

    Long application forms put Submit thousands of pixels down (M-KOPA's is ~2,850px), and it can hide in an iframe."""
    for fr in [_best_frame(page), *page.frames]:
        try:
            loc = fr.locator("button[type=submit], input[type=submit]")
            if not loc.count():
                loc = fr.get_by_role("button", name=_SUBMIT_NAME)
            if loc.count():
                loc.last.evaluate(_SHOW_JS)       # the last match: the real Submit sits at the bottom of the form
                return True
        except Exception:
            continue
    return False


def fill_form(cfg: dict[str, Any], llm, page, app: dict[str, Any], job: dict[str, Any], cv: dict[str, Any]) -> dict[str, Any]:
    fr = _best_frame(page)
    fields = fr.evaluate(EXTRACT_JS)
    report = {"filled": [], "left_blank": [], "uploaded": []}
    if not fields:
        return {**report, "error": "no form fields found (page may need a click on 'Apply')"}

    # click-through for pages that show a job description first
    prompt = (
        f"PROFILE:\n{json.dumps(cfg['candidate'], indent=1)}\n\nCV:\n{json.dumps(cv, ensure_ascii=False)[:7000]}\n\n"
        f"JOB: {job['title']} at {job['company']}\n{(job.get('description') or '')[:3000]}\n\n"
        f"FORM FIELDS:\n{json.dumps([{k: v for k, v in f.items() if k != 'value'} for f in fields if f['type'] != 'file'], indent=1)}"
    )
    answers = llm.json(MAP_SYSTEM, prompt, max_tokens=4500).get("answers", [])
    by_id = {a["id"]: a for a in answers}

    for f in fields:
        if f["type"] == "file":
            try:
                lab = (f["label"] + " " + f["name"]).lower()
                path = app["cover_path"] if ("cover" in lab and app["cover_path"]) else app["cv_path"]
                if "cover" in lab and not app["cover_path"]:
                    continue
                fr.locator(f"[data-ja='{f['id']}']").set_input_files(path)
                report["uploaded"].append((f["label"] or f["name"], Path(path).name))
            except Exception as e:
                report["left_blank"].append((f["label"] or f["name"], f"upload failed: {e}"))
            continue
        a = by_id.get(f["id"])
        val = a.get("value") if a else None
        conf = float(a.get("confidence", 0)) if a else 0
        label = f["label"] or f["name"]
        if val in (None, "") or conf < 0.55:
            if f["required"]:
                report["left_blank"].append((label, "needs you"))
            continue
        try:
            if f["tag"] == "select":
                i = pick_option(f["options"], val)
                if i is not None:
                    fr.locator(f"[data-ja='{f['id']}']").select_option(label=f["options"][i])
                else:
                    report["left_blank"].append((label, f"no matching option for '{val}'"))
                    continue
            elif f["type"] == "radio":
                idx = pick_option(f["options"], val)
                if idx is None:
                    report["left_blank"].append((label, f"no matching option for '{val}'"))
                    continue
                fr.locator(f"[data-ja='{f['id']}_{idx}']").check()
            elif f["type"] == "checkbox":
                if str(val).lower() in ("true", "yes", "checked"):
                    fr.locator(f"[data-ja='{f['id']}']").check()
            else:
                fr.locator(f"[data-ja='{f['id']}']").fill(str(val))
            report["filled"].append((label, str(val)[:80], conf))
        except Exception as e:
            report["left_blank"].append((label, f"fill error: {str(e)[:80]}"))
    return report


def review_session(cfg: dict[str, Any], db: DB, llm, app_id: int) -> None:
    """Open the form, fill it, hand control to the human. Marks submitted only on your confirmation."""
    from playwright.sync_api import sync_playwright
    from rich.console import Console
    from rich.table import Table

    con = Console()
    app = dict(db.conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone())
    job = dict(db.job(app["job_id"]))
    cv = cvmod.load_cv(cfg["paths"]["cv_data"])

    with sync_playwright() as pw:
        Path(cfg["apply"]["browser_profile_dir"]).mkdir(parents=True, exist_ok=True)
        ctx = pw.chromium.launch_persistent_context(
            cfg["apply"]["browser_profile_dir"], headless=cfg["apply"].get("headless", False),
            # fill the real window: a fixed 1280x900 viewport hangs off shorter screens and hides the bottom of the form
            no_viewport=True, args=["--start-maximized"],
        )
        page = ctx.new_page()
        page.goto(job["apply_url"], wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2500)
        for txt in ("Apply for this job", "Apply now", "Apply"):  # land on the form itself
            btn = page.get_by_role("link", name=re.compile(f"^{txt}", re.I)).first
            if btn.count() and not page.query_selector("input[type=file]"):
                try:
                    btn.click(timeout=3000)
                    page.wait_for_timeout(2500)
                    break
                except Exception:
                    pass

        if _needs_login(page):
            con.print("[yellow]This page needs a login/account. Skipping auto-fill; the tailored CV is ready at:[/]", app["cv_path"])
            input("Press Enter when done (or after applying manually)... ")
        else:
            if _has_captcha(page) and cfg["apply"].get("pause_on_captcha", True):
                con.print("[yellow]CAPTCHA present: I will fill the form, you solve the CAPTCHA and submit.[/]")
            rep = fill_form(cfg, llm, page, app, job, cv)
            if rep.get("error"):
                con.print(f"[red]{rep['error']}[/]")
            t = Table(title=f"{job['title']} @ {job['company']}")
            t.add_column("Field"); t.add_column("Value"); t.add_column("Conf")
            for lab, val, conf in rep.get("filled", []):
                t.add_row(lab[:50], val, f"{conf:.2f}")
            con.print(t)
            for lab, name in rep.get("uploaded", []):
                con.print(f"[green]uploaded[/] {name} -> {lab}")
            for lab, why in rep.get("left_blank", []):
                con.print(f"[yellow]needs you:[/] {lab} ({why})")
            db.set_application(app_id, answers_json=json.dumps(rep, default=str))

        page.bring_to_front()
        found = reveal_submit(page)
        con.print("\n[bold]Review the page, fix anything, and click Submit yourself.[/]")
        con.print("The Submit button is outlined in [bold orange1]orange[/] and scrolled into view in the browser."
                  if found else "[yellow]I could not find a Submit button: scroll to the very bottom of the form.[/]")
        while True:
            ans = input("Did you submit? [y = submitted / s = skip job / b = show Submit button again / n = not yet]: ").strip().lower()
            if ans == "b":
                page.bring_to_front()
                con.print("shown" if reveal_submit(page) else "[yellow]could not find a Submit button[/]")
                continue
            if ans == "y":
                db.set_application(app_id, status="submitted", submitted_at=now())
                db.set_job(job["id"], status="applied")
                break
            if ans == "s":
                db.set_job(job["id"], status="skipped")
                break
        ctx.close()
