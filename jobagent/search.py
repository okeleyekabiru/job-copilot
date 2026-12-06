"""Crawl sources -> dedupe -> cheap title/age filters -> eligibility."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from dateutil import parser as dtparser  # installed with google-api deps; fallback below

from . import eligibility
from .db import DB
from .sources import all_fetchers

log = logging.getLogger("jobagent.search")


def _parse_date(s: str) -> datetime | None:
    if not s:
        return None
    try:
        if s.isdigit():
            n = int(s)
            return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, tz=timezone.utc)
        d = dtparser.parse(s)
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def title_ok(job: dict[str, Any], cfg: dict[str, Any]) -> bool:
    s = cfg["search"]
    t = job["title"].lower()
    if any(re.search(rf"\b{re.escape(w)}\b", t) for w in s.get("exclude_title_words", [])):
        return False
    hay = f"{t} {job.get('description', '')[:1500].lower()}"
    kws = [k.lower() for k in s.get("keywords", [])]
    # title hit is strong; description hit needs >=2 keywords to avoid noise
    has = lambda k, text: re.search(rf"(?<![a-z0-9]){re.escape(k)}(?![a-z0-9])", text) is not None  # noqa: E731
    if any(has(k, t) for k in kws):
        return True
    return sum(has(k, hay) for k in kws) >= 2 and bool(
        re.search(r"engineer|developer|architect|lead|cto|programmer|software", t)
    )


def run(cfg: dict[str, Any], db: DB, llm=None, only: list[str] | None = None) -> dict[str, int]:
    stats = {"fetched": 0, "new": 0, "title_rejected": 0, "stale": 0, "ineligible": 0,
             "eligible": 0, "ambiguous": 0, "source_errors": 0}
    cutoff = datetime.now(timezone.utc) - timedelta(days=cfg["search"].get("min_posted_days", 21))
    for name, fn in all_fetchers(cfg):
        if only and not any(name.startswith(o) for o in only):
            continue
        try:
            jobs = fn()
        except Exception as e:
            stats["source_errors"] += 1
            log.warning("source %s failed: %s", name, e)
            continue
        log.info("%s -> %d jobs", name, len(jobs))
        stats["fetched"] += len(jobs)
        for j in jobs:
            if not j.get("title") or not j.get("url"):
                continue
            job_id, is_new = db.upsert_job(j)
            if not is_new:
                continue
            stats["new"] += 1
            d = _parse_date(j.get("posted_at", ""))
            if d and d < cutoff:
                db.set_job(job_id, status="rejected_filter", eligibility_note="stale")
                stats["stale"] += 1
                continue
            if not title_ok(j, cfg):
                db.set_job(job_id, status="rejected_filter", eligibility_note="title/keywords")
                stats["title_rejected"] += 1
                continue
            ok, why = eligibility.check(j, cfg, llm)
            if ok is False:
                db.set_job(job_id, eligible=0, eligibility_note=why, status="rejected_filter")
                stats["ineligible"] += 1
            else:
                db.set_job(job_id, eligible=None if ok is None else 1, eligibility_note=why)
                stats["eligible" if ok else "ambiguous"] += 1
    return stats
