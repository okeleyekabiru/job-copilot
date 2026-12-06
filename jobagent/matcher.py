"""Score eligible jobs against the candidate's structured CV with Claude, and queue the best."""
from __future__ import annotations

import json
import logging
from typing import Any

from .db import DB

log = logging.getLogger("jobagent.matcher")

SYSTEM = (
    "You are a blunt, accurate recruiter scoring job fit. Score only on evidence in the CV. "
    "Do not reward keyword overlap alone; weigh seniority, domain, core stack and years of experience. "
    "Penalise hard requirements the candidate clearly lacks."
)


def score_job(job: dict[str, Any], cv: dict[str, Any], llm) -> dict[str, Any]:
    prompt = f"""CANDIDATE CV (structured):
{json.dumps(cv, indent=1)[:9000]}

JOB:
Title: {job['title']}
Company: {job['company']}
Location: {job['location']}
Salary: {job.get('salary', '')}
Description:
{(job.get('description') or '')[:6000]}

Return JSON:
{{"score": 0-100,
  "reasons_for": ["max 3 short"],
  "gaps": ["max 3 short, hard requirements missing"],
  "must_have_keywords": ["up to 12 exact skills/terms from the JD that the CV truthfully supports"],
  "red_flags": ["e.g. contract-to-hire in specific country, timezone overlap demands, unpaid trial"]}}"""
    return llm.json(SYSTEM, prompt, max_tokens=700)


def run(cfg: dict[str, Any], db: DB, llm, cv: dict[str, Any], limit: int = 60) -> dict[str, int]:
    min_score = cfg["matching"]["min_score_to_queue"]
    cap = cfg["matching"]["max_queue_per_day"]
    rows = db.conn.execute(
        """SELECT * FROM jobs WHERE score IS NULL AND status='new'
           AND (eligible IS NULL OR eligible=1)
           ORDER BY eligible DESC, id DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    stats = {"scored": 0, "queued": 0, "below_threshold": 0}
    for r in rows:
        job = dict(r)
        try:
            res = score_job(job, cv, llm)
        except Exception as e:
            log.warning("scoring failed for %s: %s", job["uid"], e)
            continue
        score = int(res.get("score", 0))
        note = json.dumps({k: res.get(k) for k in ("reasons_for", "gaps", "must_have_keywords", "red_flags")})
        stats["scored"] += 1
        if score >= min_score and stats["queued"] < cap:
            db.set_job(r["id"], score=score, score_note=note, status="queued")
            stats["queued"] += 1
        else:
            db.set_job(r["id"], score=score, score_note=note,
                       status="rejected_filter" if score < min_score else "new")
            stats["below_threshold"] += score < min_score
    return stats
