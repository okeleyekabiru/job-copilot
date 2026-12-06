"""Master CV -> structured data -> per-job tailored CV (docx + pdf) and cover letter.

Truthfulness guard: tailoring may reorder, select and re-word, but may not invent employers,
titles, dates, numbers or skills. `validate_tailored` enforces the checkable parts.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt, Inches, RGBColor

SCHEMA_HINT = """{
 "name": "", "headline": "", "contact": {"email":"","phone":"","location":"","linkedin":"","github":"","website":""},
 "summary": "",
 "skills": [{"group": "Languages", "items": ["Java", "C#"]}],
 "experience": [{"company":"","title":"","location":"","start":"YYYY-MM","end":"YYYY-MM or Present","bullets":["..."]}],
 "education": [{"school":"","degree":"","year":""}],
 "certifications": [""],
 "projects": [{"name":"","description":""}]
}"""


# ---------- import ----------
def docx_text(path: str) -> str:
    d = Document(path)
    parts = [p.text for p in d.paragraphs if p.text.strip()]
    for t in d.tables:
        for row in t.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells if c.text.strip()))
    return "\n".join(parts)


def import_cv(docx_path: str, out_json: str, llm) -> dict[str, Any]:
    text = docx_text(docx_path)
    cv = llm.json(
        "You convert a CV into structured JSON. Copy facts verbatim; never add, infer or embellish. "
        "Keep every bullet and every number exactly as written. Empty string when absent.",
        f"Schema:\n{SCHEMA_HINT}\n\nCV TEXT:\n{text[:14000]}",
        max_tokens=6000,
    )
    Path(out_json).parent.mkdir(parents=True, exist_ok=True)
    Path(out_json).write_text(json.dumps(cv, indent=2, ensure_ascii=False))
    return cv


def load_cv(path: str) -> dict[str, Any]:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"{path} missing. Run: python -m jobagent import-cv")
    return json.loads(p.read_text())


# ---------- tailor ----------
TAILOR_SYSTEM = """You tailor a CV to a job description for ATS and human readers.
HARD RULES (violations make the CV unusable):
1. Never add employers, job titles, dates, degrees, certifications, or metrics that are not in the master CV.
2. Never add a skill or technology that is not evidenced in the master CV.
3. You MAY: rewrite headline and summary; reorder skills groups/items; choose and reorder the most relevant bullets
   (drop the least relevant, keep at least 3 per recent role); re-word bullets to use the JD's vocabulary when it is a
   truthful synonym (e.g. 'REST services' vs 'web APIs').
4. Keep numbers exactly as in the master. Keep it to ~2 pages: max 6 bullets per role, 3 most recent roles detailed.
5. Plain language, no buzzword stuffing, no first-person pronouns in bullets.
Return the full tailored CV as JSON in the same schema, plus a field "changes": ["short notes of what you changed and why"]."""


def tailor(cv: dict[str, Any], job: dict[str, Any], keywords: list[str], llm) -> dict[str, Any]:
    prompt = (
        f"MASTER CV JSON:\n{json.dumps(cv, ensure_ascii=False)}\n\n"
        f"TARGET JOB\nTitle: {job['title']}\nCompany: {job['company']}\n"
        f"Priority keywords (use only where truthful): {', '.join(keywords)}\n"
        f"Description:\n{(job.get('description') or '')[:6000]}"
    )
    out = llm.json(TAILOR_SYSTEM, prompt, max_tokens=7000)
    problems = validate_tailored(cv, out)
    if problems:
        # one repair attempt, then fall back to the master CV rather than ship fabricated content
        fix = llm.json(
            TAILOR_SYSTEM,
            prompt + "\n\nYour previous attempt broke these rules; fix them:\n- " + "\n- ".join(problems)
            + f"\nPrevious attempt:\n{json.dumps(out, ensure_ascii=False)}",
            max_tokens=7000,
        )
        problems = validate_tailored(cv, fix)
        out = fix if not problems else {**cv, "changes": ["FELL BACK to master CV: " + "; ".join(problems)]}
    return out


_num = re.compile(r"\d[\d,.%+kKmM$]*")


def validate_tailored(master: dict[str, Any], t: dict[str, Any]) -> list[str]:
    probs: list[str] = []
    m_exp = master.get("experience", [])
    t_exp = t.get("experience", [])
    key = lambda e: (e.get("company", "").strip().lower(), e.get("start", ""), e.get("end", ""))  # noqa: E731
    m_keys = {key(e): e for e in m_exp}
    for e in t_exp:
        k = key(e)
        if k not in m_keys:
            probs.append(f"unknown/changed role: {e.get('company')} {e.get('start')}-{e.get('end')}")
            continue
        if e.get("title", "").strip().lower() != m_keys[k].get("title", "").strip().lower():
            probs.append(f"title changed at {e.get('company')}")
    master_blob = json.dumps(master, ensure_ascii=False).lower()
    master_nums = set(_num.findall(master_blob))
    for e in t_exp:
        for b in e.get("bullets", []):
            for n in _num.findall(b.lower()):
                if n not in master_nums:
                    probs.append(f"new number '{n}' in bullet: {b[:60]}")
    m_skills = {s.lower() for g in master.get("skills", []) for s in g.get("items", [])}
    for g in t.get("skills", []):
        for s in g.get("items", []):
            if s.lower() not in m_skills and s.lower() not in master_blob:
                probs.append(f"skill not in master: {s}")
    for sec in ("education", "certifications"):
        mset = json.dumps(master.get(sec, []), ensure_ascii=False).lower()
        for item in t.get(sec, []):
            s = json.dumps(item, ensure_ascii=False).lower()
            if s not in mset and not all(v.lower() in mset for v in (item.values() if isinstance(item, dict) else [item]) if v):
                probs.append(f"{sec} changed/added: {s[:60]}")
    return probs[:12]


# ---------- render ----------
def _run(p, text, bold=False, size=10, color=None, italic=False):
    r = p.add_run(text)
    r.bold, r.italic = bold, italic
    r.font.size = Pt(size)
    r.font.name = "Calibri"
    if color:
        r.font.color.rgb = RGBColor(*color)
    return r


def _heading(doc, text):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(8)
    p.paragraph_format.space_after = Pt(2)
    _run(p, text.upper(), bold=True, size=10.5, color=(0x1F, 0x3A, 0x5F))
    # bottom border
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    pPr = p._p.get_or_add_pPr()
    b = OxmlElement("w:pBdr")
    bt = OxmlElement("w:bottom")
    for k, v in (("w:val", "single"), ("w:sz", "6"), ("w:space", "1"), ("w:color", "1F3A5F")):
        bt.set(qn(k), v)
    b.append(bt)
    pPr.append(b)


def render_docx(cv: dict[str, Any], out_path: str) -> str:
    """Single-column, no tables/images -> parses cleanly in ATS."""
    doc = Document()
    for s in doc.sections:
        s.top_margin = s.bottom_margin = Inches(0.6)
        s.left_margin = s.right_margin = Inches(0.7)
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(10)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _run(p, cv.get("name", ""), bold=True, size=18, color=(0x1F, 0x3A, 0x5F))
    if cv.get("headline"):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _run(p, cv["headline"], size=11, italic=True)
    c = cv.get("contact", {})
    line = " | ".join(x for x in (c.get("email"), c.get("phone"), c.get("location"), c.get("linkedin"),
                                   c.get("github"), c.get("website")) if x)
    if line:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _run(p, line, size=9)

    if cv.get("summary"):
        _heading(doc, "Summary")
        _run(doc.add_paragraph(), cv["summary"])

    if cv.get("skills"):
        _heading(doc, "Skills")
        for g in cv["skills"]:
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(1)
            _run(p, f"{g.get('group', '')}: ", bold=True)
            _run(p, ", ".join(g.get("items", [])))

    if cv.get("experience"):
        _heading(doc, "Experience")
        for e in cv["experience"]:
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(0)
            _run(p, e.get("title", ""), bold=True, size=10.5)
            _run(p, f" - {e.get('company', '')}", bold=True, size=10.5)
            p2 = doc.add_paragraph()
            p2.paragraph_format.space_after = Pt(1)
            _run(p2, f"{e.get('start', '')} to {e.get('end', '')}"
                     + (f" | {e['location']}" if e.get("location") else ""), italic=True, size=9)
            for b in e.get("bullets", []):
                bp = doc.add_paragraph(style="List Bullet")
                bp.paragraph_format.space_after = Pt(0)
                _run(bp, b)

    if cv.get("projects"):
        _heading(doc, "Projects")
        for pr in cv["projects"]:
            p = doc.add_paragraph()
            _run(p, f"{pr.get('name', '')}: ", bold=True)
            _run(p, pr.get("description", ""))

    if cv.get("education"):
        _heading(doc, "Education")
        for ed in cv["education"]:
            _run(doc.add_paragraph(), f"{ed.get('degree', '')}, {ed.get('school', '')} {ed.get('year', '')}".strip(", "))

    if cv.get("certifications"):
        _heading(doc, "Certifications")
        for ce in cv["certifications"]:
            _run(doc.add_paragraph(style="List Bullet"), ce)

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    doc.save(out_path)
    return out_path


def to_pdf(docx_path: str) -> str | None:
    """Best effort via LibreOffice; returns pdf path or None."""
    exe = shutil.which("soffice") or shutil.which("libreoffice")
    if not exe:
        return None
    outdir = str(Path(docx_path).parent)
    try:
        subprocess.run([exe, "--headless", "--convert-to", "pdf", "--outdir", outdir, docx_path],
                       check=True, capture_output=True, timeout=120)
    except Exception:
        return None
    pdf = str(Path(docx_path).with_suffix(".pdf"))
    return pdf if Path(pdf).exists() else None


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40]


def cover_letter(cv: dict[str, Any], job: dict[str, Any], llm, candidate_cfg: dict[str, Any]) -> str:
    return llm.text(
        "Write a complete cover letter of 300-380 words: a greeting, three short paragraphs (why this role and company; "
        "the two or three most relevant achievements from the CV, with their real numbers; what you would bring in the "
        "first months), a brief closing line and a sign-off. Plain and specific, no clichés, no flattery, "
        "no claims beyond the CV. "
        "Do not mention location restrictions unless the JD asks. Always finish the letter and sign with the candidate's name.",
        f"CV:\n{json.dumps(cv, ensure_ascii=False)[:7000]}\n\nJOB: {job['title']} at {job['company']}\n"
        f"{(job.get('description') or '')[:3500]}\n\nCandidate: {candidate_cfg.get('full_name')}",
        max_tokens=2000,
    )


def build_for_job(cfg: dict[str, Any], job: dict[str, Any], keywords: list[str], llm,
                  make_cover: bool = True) -> dict[str, Any]:
    cv = load_cv(cfg["paths"]["cv_data"])
    t = tailor(cv, job, keywords, llm)
    changes = t.pop("changes", [])
    base = f"{slug(cfg['candidate']['full_name'].split()[0])}-{slug(job['company'])}-{slug(job['title'])}-{job['id']}"
    outdir = Path(cfg["paths"]["output_dir"]) / base
    docx = render_docx(t, str(outdir / "cv.docx"))
    pdf = to_pdf(docx)
    cover_path = ""
    if make_cover:
        txt = cover_letter(t, job, llm, cfg["candidate"])
        cover_path = str(outdir / "cover_letter.txt")
        Path(cover_path).write_text(txt)
    (outdir / "changes.json").write_text(json.dumps(changes, indent=2))
    return {"cv_path": pdf or docx, "docx": docx, "cover_path": cover_path, "changes": changes}


REVISE_SYSTEM = TAILOR_SYSTEM + """

You are now REVISING an existing tailored CV according to the user's instruction. Apply the instruction
(e.g. shorten, emphasise payments experience, change tone) while obeying every HARD RULE above.
If the instruction asks for something that would break a rule (add a skill or number not in the master CV),
do not do it; explain in "changes". Return the full revised CV JSON plus "changes"."""


def revise(master: dict[str, Any], current: dict[str, Any], instruction: str, job: dict[str, Any], llm
           ) -> tuple[dict[str, Any] | None, list[str], list[str]]:
    """Returns (revised_cv or None if it could not satisfy the rules, problems, notes)."""
    base = (f"MASTER CV (the only source of truth):\n{json.dumps(master, ensure_ascii=False)}\n\n"
            f"CURRENT TAILORED CV:\n{json.dumps(current, ensure_ascii=False)}\n\n"
            f"JOB: {job['title']} at {job['company']}\n{(job.get('description') or '')[:4000]}\n\n"
            f"INSTRUCTION FROM USER: {instruction}")
    problems: list[str] = []
    for attempt in range(2):
        prompt = base if not problems else base + "\n\nYour last attempt broke these rules; fix:\n- " + "\n- ".join(problems)
        out = llm.json(REVISE_SYSTEM, prompt, max_tokens=7000)
        notes = out.pop("changes", []) if isinstance(out, dict) else []
        problems = validate_tailored(master, out)
        if not problems:
            return out, [], notes
    return None, problems, []


def revise_cover(cv: dict[str, Any], current: str, instruction: str, job: dict[str, Any], llm) -> str:
    return llm.text(
        "Revise the cover letter per the user's instruction. Keep it plain and specific, no clichés or flattery, "
        "and make no claim that is not supported by the CV. Keep roughly the current length unless the instruction "
        "says otherwise, and always return the complete letter, finished and signed. Return only the letter text.",
        f"CV:\n{json.dumps(cv, ensure_ascii=False)[:6000]}\n\nJOB: {job['title']} at {job['company']}\n"
        f"CURRENT LETTER:\n{current}\n\nINSTRUCTION: {instruction}", max_tokens=2000)


def keywords_from_job(job: dict[str, Any]) -> list[str]:
    try:
        return json.loads(job.get("score_note") or "{}").get("must_have_keywords") or []
    except (json.JSONDecodeError, AttributeError):
        return []


def output_dir_for(cfg: dict[str, Any], job: dict[str, Any]) -> Path:
    base = f"{slug(cfg['candidate']['full_name'].split()[0])}-{slug(job['company'])}-{slug(job['title'])}-{job['id']}"
    return Path(cfg["paths"]["output_dir"]) / base
