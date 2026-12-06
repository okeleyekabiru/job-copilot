"""Laptop <-> Render sync. Env: JOBAGENT_URL (https://your-app.onrender.com), API_TOKEN."""
from __future__ import annotations

import os
from pathlib import Path

import requests

from .db import DB


def _conf():
    url, tok = os.environ.get("JOBAGENT_URL", "").rstrip("/"), os.environ.get("API_TOKEN", "")
    if not url or not tok:
        raise RuntimeError("Set JOBAGENT_URL and API_TOKEN in your environment.")
    return url, {"Authorization": f"Bearer {tok}"}


def pull(db: DB) -> int:
    """Copy the server's review queue into the local DB. Returns number of new jobs."""
    url, h = _conf()
    r = requests.get(f"{url}/api/queue", headers=h, timeout=60)
    r.raise_for_status()
    new = 0
    for j in r.json():
        _, is_new = db.upsert_job({**j, "raw": {}})
        row = db.conn.execute("SELECT id, status FROM jobs WHERE uid=?", (j["uid"],)).fetchone()
        if is_new:
            db.set_job(row["id"], eligible=j["eligible"], eligibility_note=j["eligibility_note"],
                       score=j["score"], score_note=j["score_note"], status="queued")
            new += 1
    return new


def push_outcome(job: dict, app: dict | None) -> bool:
    """Tell the server what happened so its dashboard and Gmail matching know. Best effort."""
    try:
        url, h = _conf()
    except RuntimeError:
        return False
    if job["status"] == "applied" and app:
        body = {"uid": job["uid"], "status": "submitted", "submitted_at": app["submitted_at"], "cv_path": app["cv_path"]}
    elif job["status"] == "skipped":
        body = {"uid": job["uid"], "status": "skipped"}
    else:
        return False
    return requests.post(f"{url}/api/application", json=body, headers=h, timeout=30).ok


def pull_approved(db: DB, outdir: str) -> list[tuple[int, str]]:
    """Download approved CVs/letters and create local job + application rows ready for `apply`.
    Returns [(local_job_id, 'title @ company'), ...]."""
    url, h = _conf()
    r = requests.get(f"{url}/api/approved", headers=h, timeout=60)
    r.raise_for_status()
    got = []
    for a in r.json():
        job_id, _ = db.upsert_job({**a, "source": a["uid"].split(":")[0], "raw": {}})
        if db.application_for_job(job_id):
            continue
        d = Path(outdir) / f"remote-{a['app_id']}"
        d.mkdir(parents=True, exist_ok=True)
        paths = {}
        for kind in ("cv", "cover"):
            f = requests.get(f"{url}/api/application/{a['app_id']}/file/{kind}", headers=h, timeout=60)
            if f.ok:
                ext = Path(a[f"{kind}_path"]).suffix or (".pdf" if kind == "cv" else ".txt")
                paths[kind] = str(d / f"{kind}{ext}")
                Path(paths[kind]).write_bytes(f.content)
        db.create_application(job_id, paths.get("cv", ""), paths.get("cover", ""))
        db.set_job(job_id, status="prepared", score=a["score"], score_note=a["score_note"],
                   eligible=a["eligible"], eligibility_note=a["eligibility_note"])
        got.append((job_id, f"{a['title']} @ {a['company']}"))
    return got
