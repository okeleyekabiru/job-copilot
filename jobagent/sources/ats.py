"""Public job-board APIs of the big ATS vendors. Poll company boards directly.
Add company slugs in config.yaml; most startups use one of these three."""
from __future__ import annotations

from . import get_json, make


def greenhouse(slug: str) -> list[dict]:
    data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
    out = []
    for j in data.get("jobs", []):
        out.append(make(f"greenhouse:{slug}", j["id"], j.get("title"), slug,
                        (j.get("location") or {}).get("name", ""), j.get("absolute_url"),
                        j.get("content"), posted_at=j.get("updated_at", ""), raw={"ats": "greenhouse"}))
    return out


def lever(slug: str) -> list[dict]:
    data = get_json(f"https://api.lever.co/v0/postings/{slug}?mode=json")
    out = []
    for j in data:
        cats = j.get("categories") or {}
        loc = cats.get("location", "") or ""
        if j.get("workplaceType"):
            loc = f"{loc} ({j['workplaceType']})"
        out.append(make(f"lever:{slug}", j["id"], j.get("text"), slug, loc, j.get("hostedUrl"),
                        j.get("descriptionPlain") or j.get("description"),
                        apply_url=j.get("applyUrl") or j.get("hostedUrl"),
                        posted_at=str(j.get("createdAt", "")), raw={"ats": "lever"}))
    return out


def ashby(slug: str) -> list[dict]:
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true")
    out = []
    for j in data.get("jobs", []):
        loc = j.get("location", "") or ""
        if j.get("isRemote"):
            loc = f"Remote - {loc}" if loc else "Remote"
        comp = (j.get("compensation") or {}).get("compensationTierSummary", "")
        out.append(make(f"ashby:{slug}", j["id"], j.get("title"), slug, loc, j.get("jobUrl"),
                        j.get("descriptionPlain") or j.get("descriptionHtml"),
                        apply_url=j.get("applyUrl") or j.get("jobUrl"),
                        posted_at=j.get("publishedAt", ""), salary=comp, raw={"ats": "ashby"}))
    return out
