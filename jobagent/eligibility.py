"""Decide whether a remote job is open to someone living in Nigeria.

Three-valued: True / False / None (ambiguous -> optional LLM check).
Rules are deliberately conservative: a hard geographic restriction always wins.
"""
from __future__ import annotations

import re
from typing import Any

STRONG_DESC_ALLOW = [
    r"\bnigeria\b", r"\bafrica\b", r"work from anywhere", r"\bworldwide\b",
    r"anywhere in the world", r"open to candidates globally", r"\bfully global\b",
]
# Restrictions that commonly hide in the description body
DESC_DENY = [
    r"\bmust (?:be|reside|live) (?:located )?in (?:the )?(?:us|u\.s\.|usa|united states|uk|canada|eu|europe)\b",
    r"\b(?:us|usa|u\.s\.)[- ](?:based|residents?|citizens?) only\b",
    r"\bauthorized to work in (?:the )?(?:us|u\.s\.|united states|uk|canada)\b",
    r"\bno (?:visa )?sponsorship\b.*\b(?:us|united states)\b",
    r"\bsecurity clearance\b",
    r"\bmust be (?:a )?(?:us|u\.s\.) (?:citizen|resident)\b",
    r"\bhybrid\b", r"\bon-?site\b(?! optional)",
    r"\b(?:overlap|work) (?:with|in) (?:us|pst|est|pacific|eastern) (?:hours|time ?zone)",
]


COUNTRIES = [
    "usa", "united states", "u.s.", "canada", "mexico", "brazil", "argentina", "colombia", "chile", "peru", "latam",
    "latin america", "uk", "united kingdom", "england", "ireland", "germany", "france", "spain", "portugal", "italy",
    "netherlands", "belgium", "poland", "sweden", "norway", "denmark", "finland", "switzerland", "austria", "czech",
    "romania", "bulgaria", "hungary", "greece", "ukraine", "lithuania", "latvia", "estonia", "europe", "eu", "emea",
    "india", "pakistan", "philippines", "indonesia", "vietnam", "singapore", "japan", "korea", "china", "australia",
    "new zealand", "oceania", "apac", "asia", "israel", "turkey", "uae", "dubai", "saudi arabia", "north america",
    "south africa", "kenya", "egypt", "ghana", "us", "hong kong", "new york", "san francisco", "seattle",
    "austin", "boston", "chicago", "los angeles", "denver", "london", "berlin", "paris", "amsterdam", "toronto",
    "vancouver", "dublin", "tel aviv", "sydney", "bangalore", "mumbai",
]
# Countries that can coexist with an African/worldwide allowance are handled by allow-first below.


def _has(text: str, phrases: list[str]) -> str | None:
    t = text.lower()
    for p in phrases:
        if re.search(r"(?<![a-z])" + re.escape(p.lower()) + r"(?![a-z])", t):
            return p
    return None


def rule_check(job: dict[str, Any], cfg: dict[str, Any]) -> tuple[bool | None, str]:
    el = cfg.get("eligibility", {})
    allow, deny = el.get("allow_phrases", []), el.get("deny_phrases", [])
    loc = (job.get("location") or "").strip()
    desc = (job.get("description") or "")[:6000]

    hit = _has(loc, deny)
    if hit:
        return False, f"location restricted: '{hit}'"
    if re.search(r"hybrid|on-?site|in-?office", loc, re.I):
        return False, "not fully remote (location)"
    for p in DESC_DENY:
        m = re.search(p, desc, re.I)
        if m:
            txt = m.group(0).lower()
            if "hybrid" in txt or "on-site" in txt or "onsite" in txt:
                if re.search(r"\bremote\b", loc, re.I) and not re.search(r"hybrid|on-?site", loc, re.I):
                    continue  # location says remote; stray word in text
                return False, f"not fully remote: '{m.group(0)}'"
            return False, f"description restriction: '{m.group(0)}'"
    hit = _has(desc[:2500], deny)
    if hit:
        return False, f"description restricted: '{hit}'"

    hit = _has(loc, allow)
    if hit:
        return True, f"location open: '{hit}'"
    c = _has(loc, COUNTRIES) or (re.search(r",\s*[A-Z]{2}\b", loc) and "US state") or None
    if c:
        return False, f"location locked to '{c}' (Nigeria not listed)"
    for p in STRONG_DESC_ALLOW:
        if re.search(p, desc, re.I):
            return True, f"description open: /{p}/"
    return None, "location ambiguous"


def llm_check(job: dict[str, Any], llm) -> tuple[bool | None, str]:
    prompt = (
        "A candidate lives in Lagos, Nigeria and wants a fully remote job (contractor/EOR is fine).\n"
        "Decide from the posting whether someone resident in Nigeria could plausibly be hired.\n"
        'Return JSON: {"eligible": true|false|null, "reason": "<=20 words"}.\n'
        "Use false for country/region locks excluding Nigeria, payroll-in-country-only, or on-site/hybrid. "
        "Use null only if truly undeterminable.\n\n"
        f"TITLE: {job['title']}\nCOMPANY: {job['company']}\nLOCATION: {job['location']}\n"
        f"DESCRIPTION (truncated):\n{(job.get('description') or '')[:3500]}"
    )
    r = llm.json("You screen job postings for geographic eligibility.", prompt, fast=True, max_tokens=200)
    return r.get("eligible"), "llm: " + str(r.get("reason", ""))


def check(job: dict[str, Any], cfg: dict[str, Any], llm=None) -> tuple[bool | None, str]:
    ok, why = rule_check(job, cfg)
    if ok is None and llm is not None and cfg.get("eligibility", {}).get("llm_for_ambiguous", True):
        try:
            return llm_check(job, llm)
        except Exception as e:  # network/API hiccup: stay ambiguous, don't drop
            return None, f"{why}; llm failed: {e}"
    return ok, why
