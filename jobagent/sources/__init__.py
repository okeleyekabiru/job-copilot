"""Job sources. Each fetcher returns normalized dicts:
uid, source, title, company, location, url, apply_url, description, posted_at, salary, raw
A failing source never stops the others."""
from __future__ import annotations

import html
import logging
import re
from typing import Any, Callable

import requests

log = logging.getLogger("jobagent.sources")
UA = {"User-Agent": "job-agent/0.1 (personal job search; contact: owner)"}


def get_json(url: str, **kw: Any) -> Any:
    r = requests.get(url, headers=UA, timeout=30, **kw)
    r.raise_for_status()
    return r.json()


def strip_html(s: str | None) -> str:
    if not s:
        return ""
    s = re.sub(r"<(script|style).*?</\1>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<br\s*/?>|</p>|</li>|</h\d>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", s)).strip()


def make(source: str, ext_id: Any, title: str, company: str, location: str, url: str,
         description: str = "", apply_url: str = "", posted_at: str = "", salary: str = "",
         raw: dict | None = None) -> dict[str, Any]:
    return {
        "uid": f"{source}:{ext_id}", "source": source, "title": (title or "").strip(),
        "company": (company or "").strip(), "location": (location or "").strip(),
        "url": url, "apply_url": apply_url or url, "description": strip_html(description),
        "posted_at": posted_at or "", "salary": salary or "", "raw": raw or {},
    }


from . import aggregators, ats  # noqa: E402


def all_fetchers(cfg: dict[str, Any]) -> list[tuple[str, Callable[[], list[dict]]]]:
    s = cfg.get("search", {})
    kws = s.get("keywords", [])
    fetchers: list[tuple[str, Callable[[], list[dict]]]] = [
        ("remotive", lambda: aggregators.remotive(kws)),
        ("remoteok", aggregators.remoteok),
        ("jobicy", aggregators.jobicy),
        ("himalayas", aggregators.himalayas),
        ("weworkremotely", aggregators.weworkremotely),
    ]
    for slug in s.get("greenhouse_boards", []):
        fetchers.append((f"greenhouse:{slug}", lambda slug=slug: ats.greenhouse(slug)))
    for slug in s.get("lever_boards", []):
        fetchers.append((f"lever:{slug}", lambda slug=slug: ats.lever(slug)))
    for slug in s.get("ashby_boards", []):
        fetchers.append((f"ashby:{slug}", lambda slug=slug: ats.ashby(slug)))
    return fetchers
