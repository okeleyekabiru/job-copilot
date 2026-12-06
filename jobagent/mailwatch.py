"""Gmail monitor: find replies to your applications, classify, update status, surface what needs action.
Read-only scope: the agent can never send, delete or modify mail."""
from __future__ import annotations

import base64
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from .db import DB, now

log = logging.getLogger("jobagent.mail")
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
RANK = {"submitted": 1, "acknowledged": 2, "assessment": 3, "interview": 4, "offer": 5}
CATEGORY_TO_STATUS = {"acknowledgement": "acknowledged", "assessment": "assessment",
                      "interview": "interview", "offer": "offer", "rejection": "rejected"}
QUERY = ('newer_than:{d}d (application OR applied OR interview OR candidate OR candidacy OR position OR '
         'role OR recruiter OR "next steps" OR assessment OR offer OR "thank you for your interest")')


def gmail_service(cfg: dict[str, Any]):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    e = cfg["email"]
    creds = None
    tok = Path(e["token_file"])
    if tok.exists():
        creds = Credentials.from_authorized_user_file(str(tok), SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if os.environ.get("RENDER") or os.environ.get("JOBAGENT_HEADLESS"):
                raise RuntimeError("Gmail token missing/expired on server. Re-run `python -m jobagent mail` on your "
                                   "laptop and upload data/gmail_token.json as the Render secret file.")
            flow = InstalledAppFlow.from_client_secrets_file(e["credentials_file"], SCOPES)
            creds = flow.run_local_server(port=0)
        tok.parent.mkdir(parents=True, exist_ok=True)
        tok.write_text(creds.to_json())
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _body(payload: dict) -> str:
    def walk(p):
        if p.get("mimeType", "").startswith("text/plain") and p.get("body", {}).get("data"):
            yield base64.urlsafe_b64decode(p["body"]["data"]).decode("utf-8", "replace")
        for c in p.get("parts", []) or []:
            yield from walk(c)
    txt = "\n".join(walk(payload))
    if not txt and payload.get("body", {}).get("data"):
        raw = base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", "replace")
        txt = re.sub(r"<[^>]+>", " ", raw)
    return re.sub(r"\s+", " ", txt).strip()


def fetch_recent(svc, days: int, max_n: int = 100) -> list[dict[str, Any]]:
    ids = svc.users().messages().list(userId="me", q=QUERY.format(d=days), maxResults=max_n).execute().get("messages", [])
    out = []
    for m in ids:
        full = svc.users().messages().get(userId="me", id=m["id"], format="full").execute()
        h = {x["name"].lower(): x["value"] for x in full["payload"].get("headers", [])}
        try:
            when = parsedate_to_datetime(h.get("date", "")).astimezone(timezone.utc).isoformat(timespec="seconds")
        except Exception:
            when = now()
        out.append({"gmail_id": m["id"], "sender": h.get("from", ""), "subject": h.get("subject", ""),
                    "received_at": when, "body": _body(full["payload"])[:4000]})
    return out


def match_application(msg: dict[str, Any], apps: list) -> int | None:
    """Cheap match: company name appears in sender/subject/body. Returns application id or None."""
    hay = f"{msg['sender']} {msg['subject']} {msg['body'][:1500]}".lower()
    best, best_len = None, 0
    for a in apps:
        name = re.sub(r"\b(inc|llc|ltd|limited|gmbh|corp|co)\b\.?", "", a["company"].lower()).strip()
        if len(name) >= 3 and name in hay and len(name) > best_len:
            best, best_len = a["id"], len(name)
    return best


def classify(llm, msg: dict[str, Any], candidates: list[str]) -> dict[str, Any]:
    prompt = (
        "Classify this email received by a job seeker.\n"
        f"Companies they applied to: {', '.join(candidates)[:1500]}\n\n"
        f"FROM: {msg['sender']}\nSUBJECT: {msg['subject']}\nBODY: {msg['body'][:2500]}\n\n"
        'Return JSON: {"category": "acknowledgement|interview|assessment|rejection|offer|recruiter_outreach|other",'
        ' "company": "<company it concerns or empty>", "summary": "<=25 words",'
        ' "action_needed": "<what the candidate must do and any deadline, or empty>"}'
    )
    return llm.json("You triage job-search email accurately. Rejections often sound polite; be literal.",
                    prompt, fast=True, max_tokens=300)


def notify(title: str, body: str) -> None:
    import shutil, subprocess, sys
    topic = os.environ.get("NTFY_TOPIC")
    if topic:  # phone push via ntfy.sh (install the ntfy app, subscribe to your secret topic)
        try:
            import requests
            requests.post(f"https://ntfy.sh/{topic}", data=body[:500].encode(), headers={"Title": title[:80]}, timeout=10)
        except Exception:
            pass
        return
    try:
        if sys.platform == "darwin":
            subprocess.run(["osascript", "-e", f'display notification "{body[:180]}" with title "{title[:60]}"'], check=False)
        elif shutil.which("notify-send"):
            subprocess.run(["notify-send", title, body[:200]], check=False)
    except Exception:
        pass


def run_once(cfg: dict[str, Any], db: DB, llm, svc=None) -> list[dict[str, Any]]:
    svc = svc or gmail_service(cfg)
    apps = [dict(a) for a in db.open_applications() if a["status"] not in ("prepared", "approved")]
    if not apps:
        log.info("no submitted applications to track yet")
        return []
    names = [a["company"] for a in apps]
    events = []
    for msg in fetch_recent(svc, cfg["email"].get("lookback_days", 30)):
        if db.email_seen(msg["gmail_id"]):
            continue
        app_id = match_application(msg, apps)
        c = classify(llm, msg, names)
        if not app_id and c.get("company"):
            app_id = match_application({**msg, "sender": c["company"], "subject": "", "body": ""}, apps)
        cat = c.get("category", "other")
        db.add_email(gmail_id=msg["gmail_id"], application_id=app_id, sender=msg["sender"], subject=msg["subject"],
                     received_at=msg["received_at"], category=cat, summary=c.get("summary", ""),
                     action_needed=c.get("action_needed", ""))
        if not app_id or cat in ("other", "recruiter_outreach"):
            continue
        new_status = CATEGORY_TO_STATUS.get(cat)
        cur = next(a for a in apps if a["id"] == app_id)["status"]
        if new_status and (new_status == "rejected" or RANK.get(new_status, 0) > RANK.get(cur, 0)):
            db.set_application(app_id, status=new_status, last_event_at=msg["received_at"])
            for a in apps:
                if a["id"] == app_id:
                    a["status"] = new_status
        ev = {"application_id": app_id, "company": next(a["company"] for a in apps if a["id"] == app_id),
              "category": cat, "summary": c.get("summary", ""), "action": c.get("action_needed", ""),
              "subject": msg["subject"]}
        events.append(ev)
        if cat in ("interview", "assessment", "offer") or ev["action"]:
            notify(f"{ev['company']}: {cat}", ev["action"] or ev["summary"])
    return events


def mark_ghosted(db: DB, days: int = 21) -> int:
    cut = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    cur = db.conn.execute(
        "UPDATE applications SET status='ghosted' WHERE status IN ('submitted','acknowledged') AND last_event_at < ?", (cut,))
    db.conn.commit()
    return cur.rowcount
