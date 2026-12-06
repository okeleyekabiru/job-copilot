"""Remote-job aggregators with public JSON/RSS feeds."""
from __future__ import annotations

import feedparser

from . import get_json, make


def remotive(keywords: list[str]) -> list[dict]:
    out, seen = [], set()
    # one broad call (software-dev category) plus a few keyword searches
    queries = [None] + keywords[:6]
    for q in queries:
        url = "https://remotive.com/api/remote-jobs?category=software-dev" if q is None \
            else f"https://remotive.com/api/remote-jobs?search={q}"
        try:
            data = get_json(url)
        except Exception:
            continue
        for j in data.get("jobs", []):
            if j["id"] in seen:
                continue
            seen.add(j["id"])
            out.append(make("remotive", j["id"], j.get("title"), j.get("company_name"),
                            j.get("candidate_required_location"), j.get("url"),
                            j.get("description"), posted_at=j.get("publication_date", ""),
                            salary=j.get("salary", ""), raw=j))
    return out


def remoteok() -> list[dict]:
    data = get_json("https://remoteok.com/api")
    out = []
    for j in data:
        if not isinstance(j, dict) or "position" not in j:
            continue  # first element is a legal notice
        sal = ""
        if j.get("salary_min") or j.get("salary_max"):
            sal = f"{j.get('salary_min', '')}-{j.get('salary_max', '')} USD"
        out.append(make("remoteok", j.get("id"), j["position"], j.get("company"),
                        j.get("location") or "Worldwide", j.get("url"), j.get("description"),
                        apply_url=j.get("apply_url") or j.get("url"),
                        posted_at=j.get("date", ""), salary=sal, raw={"tags": j.get("tags")}))
    return out


def jobicy() -> list[dict]:
    data = get_json("https://jobicy.com/api/v2/remote-jobs?count=100&industry=dev")
    out = []
    for j in data.get("jobs", []):
        out.append(make("jobicy", j["id"], j.get("jobTitle"), j.get("companyName"),
                        j.get("jobGeo"), j.get("url"), j.get("jobDescription"),
                        posted_at=j.get("pubDate", ""), raw={}))
    return out


def himalayas() -> list[dict]:
    out = []
    for offset in (0, 20, 40, 60):
        try:
            data = get_json(f"https://himalayas.app/jobs/api?limit=20&offset={offset}")
        except Exception:
            break
        for j in data.get("jobs", []):
            loc = ", ".join(j.get("locationRestrictions") or []) or "Worldwide"
            out.append(make("himalayas", j.get("guid") or j.get("applicationLink"), j.get("title"),
                            j.get("companyName"), loc, j.get("applicationLink"),
                            j.get("description") or j.get("excerpt"),
                            posted_at=str(j.get("pubDate", "")), raw={}))
    return out


def weworkremotely() -> list[dict]:
    feed = feedparser.parse("https://weworkremotely.com/categories/remote-programming-jobs.rss")
    out = []
    for e in feed.entries:
        title = e.get("title", "")
        company, _, role = title.partition(":")
        region = e.get("region", "") or e.get("location", "")
        out.append(make("weworkremotely", e.get("id") or e.get("link"), role.strip() or title,
                        company.strip(), region or "See description", e.get("link"),
                        e.get("summary", ""), posted_at=e.get("published", ""), raw={}))
    return out
