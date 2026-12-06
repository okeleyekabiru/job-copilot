"""Add a single job by link or pasted text.

Fetching a user-supplied URL from the server is an SSRF risk, so it is locked down: http/https only, ports 80/443 only,
every hop (including redirects) must resolve to a public IP, the connected peer is re-checked, size and time are capped.
LinkedIn is never fetched (its terms forbid automated access and it serves a login wall); paste the text instead.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import socket
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests

from .sources import strip_html

MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 4
TIMEOUT = 15
BLOCKED_SITES = ("linkedin.com",)
UA = {"User-Agent": "job-agent/0.1 (personal job search; reads one public job page you asked for)",
      "Accept": "text/html,application/xhtml+xml"}


class AddJobError(ValueError):
    """A problem the user can act on; the message is safe to show."""


def is_blocked_site(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in BLOCKED_SITES)


def normalise_url(url: str) -> str:
    """Validate the shape of a user-supplied link. Only plain http(s) links to a named host are accepted."""
    url = (url or "").strip()
    if len(url) > 2000:
        raise AddJobError("That link is too long.")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise AddJobError("Use a full link starting with http:// or https://")
    if parts.username or parts.password:
        raise AddJobError("Links containing a username or password are not accepted.")
    try:
        port = parts.port
    except ValueError:
        raise AddJobError("That link has an invalid port.")
    if port not in (None, 80, 443):
        raise AddJobError("Only standard web ports (80/443) are allowed.")
    return url


def _public_ip(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip.split("%")[0]).is_global
    except ValueError:
        return False


def check_host(host: str) -> None:
    """Raise unless every address the name resolves to is a public one."""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise AddJobError("Could not find that website.")
    if not infos or not all(_public_ip(i[4][0]) for i in infos):
        raise AddJobError("That address is not a public website, so it was not fetched.")


def _http_get(url: str) -> requests.Response:  # separate so tests can stub the network
    return requests.get(url, headers=UA, timeout=TIMEOUT, allow_redirects=False, stream=True)


def _peer_ok(resp: requests.Response) -> bool:
    """Re-check the IP we actually connected to (guards against DNS changing between check and connect)."""
    try:
        peer = resp.raw._connection.sock.getpeername()[0]
    except Exception:
        return True            # not observable (e.g. connection already pooled); the pre-check still applied
    return _public_ip(peer)


def fetch_page(url: str) -> str:
    """Return the HTML of one public page, or raise AddJobError."""
    for _ in range(MAX_REDIRECTS + 1):
        url = normalise_url(url)
        if is_blocked_site(url):
            raise AddJobError("LinkedIn does not allow automated reading. Paste the job title, company and description instead.")
        check_host(urlsplit(url).hostname)
        try:
            resp = _http_get(url)
        except requests.RequestException:
            raise AddJobError("Could not open that page (timed out or refused).")
        try:
            if not _peer_ok(resp):
                raise AddJobError("That address is not a public website, so it was not fetched.")
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("Location")
                if not loc:
                    raise AddJobError("The page redirected without saying where.")
                url = urljoin(url, loc)
                continue
            if resp.status_code >= 400:
                raise AddJobError(f"The site answered with an error ({resp.status_code}). Paste the job text instead.")
            ctype = resp.headers.get("Content-Type", "").lower()
            if "html" not in ctype:
                raise AddJobError("That link is not a web page (it may be a PDF or file). Paste the job text instead.")
            data = b""
            for chunk in resp.iter_content(65536):
                data += chunk
                if len(data) > MAX_BYTES:
                    raise AddJobError("That page is too large to read.")
            return data.decode(resp.encoding or "utf-8", errors="replace")
        finally:
            resp.close()
    raise AddJobError("Too many redirects.")


# ---------- parsing ----------
def _jobposting_nodes(obj: Any):
    if isinstance(obj, list):
        for x in obj:
            yield from _jobposting_nodes(x)
    elif isinstance(obj, dict):
        t = obj.get("@type")
        if t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t):
            yield obj
        for v in obj.values():
            if isinstance(v, (list, dict)):
                yield from _jobposting_nodes(v)


def _name(x: Any) -> str:
    if isinstance(x, dict):
        return str(x.get("name") or "")
    return str(x or "")


def _location(jp: dict) -> str:
    parts = []
    locs = jp.get("jobLocation")
    for loc in (locs if isinstance(locs, list) else [locs] if locs else []):
        a = loc.get("address", {}) if isinstance(loc, dict) else {}
        if isinstance(a, dict):
            bits = [a.get("addressLocality"), a.get("addressRegion"), _name(a.get("addressCountry"))]
            parts.append(", ".join(str(b) for b in bits if b))
        elif a:
            parts.append(str(a))
    reqs = jp.get("applicantLocationRequirements")
    for r in (reqs if isinstance(reqs, list) else [reqs] if reqs else []):
        if _name(r):
            parts.append(_name(r))
    out = "; ".join(p for p in parts if p)
    if str(jp.get("jobLocationType", "")).upper() == "TELECOMMUTE":
        out = ("Remote - " + out) if out else "Remote"
    return out


def _salary(jp: dict) -> str:
    bs = jp.get("baseSalary")
    if not isinstance(bs, dict):
        return ""
    v = bs.get("value", {})
    cur = bs.get("currency") or (v.get("currency") if isinstance(v, dict) else "") or ""
    if isinstance(v, dict) and (v.get("minValue") or v.get("maxValue")):
        lo, hi = v.get("minValue"), v.get("maxValue")
        return f"{cur} {lo}-{hi}".strip() if lo and hi else f"{cur} {lo or hi}".strip()
    return f"{cur} {v}".strip() if v and not isinstance(v, dict) else ""


def parse_job(page: str, url: str = "") -> dict[str, Any]:
    """Pull title/company/location/description out of a job page. structured=True means it had real JobPosting data."""
    for m in re.finditer(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            data = json.loads(m.group(1).strip())
        except ValueError:
            continue
        for jp in _jobposting_nodes(data):
            return {"title": strip_html(str(jp.get("title") or "")), "company": strip_html(_name(jp.get("hiringOrganization"))),
                    "location": _location(jp), "description": strip_html(str(jp.get("description") or "")),
                    "salary": _salary(jp), "posted_at": str(jp.get("datePosted") or ""), "structured": True}

    def meta(prop):
        m = re.search(rf'<meta[^>]+(?:property|name)=["\']{prop}["\'][^>]+content=["\']([^"\']*)["\']', page, re.I) or \
            re.search(rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name)=["\']{prop}["\']', page, re.I)
        return strip_html(m.group(1)) if m else ""
    t = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
    raw_title = meta("og:title") or (strip_html(t.group(1)) if t else "")
    title, company = _split_title(raw_title)
    body = re.sub(r"<(nav|header|footer|aside|form|select|noscript)\b.*?</\1>", " ", page, flags=re.S | re.I)
    body = re.sub(r"</(div|section|tr|ul|ol|table|article)>", "\n", body, flags=re.I)   # so layout blocks become separate lines
    # company is left blank unless the title says it: og:site_name is usually the job board, not the employer
    return {"title": title, "company": company, "location": "", "description": _main_text(strip_html(body))[:15000],
            "salary": "", "posted_at": "", "structured": False}


def _split_title(t: str) -> tuple[str, str]:
    """'Business Strategy Manager Job at Acme | Board' -> ('Business Strategy Manager', 'Acme')."""
    t = re.split(r"\s+[|–—]\s+|\s+-\s+(?=[^-]*$)", t.strip())[0].strip()      # drop a trailing ' | Site Name'
    m = re.match(r"^(.+?)(?:\s+(?:job|jobs|vacancy|position|role|opening))?\s+at\s+(.+)$", t, re.I)
    return (m.group(1).strip(), m.group(2).strip()) if m else (t, "")


_TAIL = re.compile(r"^(?:similar|related|recommended|more|other|latest)\s+(?:jobs|vacancies|positions|roles|openings)\b"
                   r"|^(?:jobs|you may|you might)\s+(?:also\s+)?(?:like|interest)|^share\s+(?:this|job)", re.I)


def _main_text(text: str) -> str:
    """Pick the longest run of prose lines. Menus, filters and footers are short lines; the job text is the long stretch."""
    lines = [ln.strip() for ln in text.splitlines()]
    end = next((i for i, ln in enumerate(lines) if _TAIL.match(ln)), len(lines))     # drop "Similar jobs" etc. and all after
    lines = lines[:end]
    best, cur, gap, best_len, cur_len = [], [], 0, 0, 0
    for ln in lines:
        if not ln:
            continue                              # blank lines only separate paragraphs
        if len(ln) >= 45:
            cur.append(ln); cur_len += len(ln); gap = 0
        elif ln and cur and gap < 4:
            cur.append(ln); gap += 1               # short lines (headings, bullets) inside the run are kept
        elif cur:
            while cur and len(cur[-1]) < 45:
                cur.pop()                         # trim short lines left dangling at the end
            if cur_len > best_len:
                best, best_len = cur, cur_len
            cur, cur_len, gap = [], 0, 0
    while cur and len(cur[-1]) < 45:
        cur.pop()
    if cur_len > best_len:
        best = cur
    return "\n".join(best) or text


def job_uid(url: str, title: str, company: str) -> str:
    key = url.strip().rstrip("/").lower() if url else f"{title.strip().lower()}|{company.strip().lower()}"
    return "manual:" + hashlib.sha1(key.encode()).hexdigest()[:16]
