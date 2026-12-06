"""SQLite persistence. One file, no server."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    uid           TEXT UNIQUE NOT NULL,       -- source:external_id
    source        TEXT NOT NULL,
    title         TEXT NOT NULL,
    company       TEXT NOT NULL,
    location      TEXT DEFAULT '',
    url           TEXT NOT NULL,
    apply_url     TEXT DEFAULT '',
    description   TEXT DEFAULT '',
    posted_at     TEXT DEFAULT '',
    salary        TEXT DEFAULT '',
    eligible      INTEGER,                    -- 1 yes, 0 no, NULL unknown
    eligibility_note TEXT DEFAULT '',
    score         INTEGER,
    score_note    TEXT DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'new', -- new|rejected_filter|queued|prepared|applied|skipped|closed
    first_seen    TEXT NOT NULL,
    raw           TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);

CREATE TABLE IF NOT EXISTS applications (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id        INTEGER NOT NULL REFERENCES jobs(id),
    cv_path       TEXT DEFAULT '',
    cover_path    TEXT DEFAULT '',
    answers_json  TEXT DEFAULT '{}',
    status        TEXT NOT NULL DEFAULT 'prepared', -- prepared|submitted|acknowledged|assessment|interview|offer|rejected|ghosted
    submitted_at  TEXT DEFAULT '',
    last_event_at TEXT DEFAULT '',
    notes         TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS emails (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    gmail_id      TEXT UNIQUE NOT NULL,
    application_id INTEGER REFERENCES applications(id),
    sender        TEXT, subject TEXT, received_at TEXT,
    category      TEXT,                       -- acknowledgement|interview|assessment|rejection|offer|other
    summary       TEXT, action_needed TEXT
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DB:
    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(applications)")}
        for col, ddl in (("cv_json", "TEXT DEFAULT ''"), ("cover_text", "TEXT DEFAULT ''"),
                         ("ai_log", "TEXT DEFAULT '[]'")):
            if col not in have:
                self.conn.execute(f"ALTER TABLE applications ADD COLUMN {col} {ddl}")
        self.conn.commit()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        try:
            yield self.conn
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    # ---- jobs ----
    def upsert_job(self, j: dict[str, Any]) -> tuple[int, bool]:
        """Insert if new. Returns (job_id, is_new)."""
        row = self.conn.execute("SELECT id FROM jobs WHERE uid=?", (j["uid"],)).fetchone()
        if row:
            return row["id"], False
        with self.tx() as c:
            cur = c.execute(
                """INSERT INTO jobs (uid,source,title,company,location,url,apply_url,
                   description,posted_at,salary,first_seen,raw)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    j["uid"], j["source"], j["title"], j["company"], j.get("location", ""),
                    j["url"], j.get("apply_url") or j["url"], j.get("description", ""),
                    j.get("posted_at", ""), j.get("salary", ""), now(),
                    json.dumps(j.get("raw", {}))[:20000],
                ),
            )
            return cur.lastrowid, True

    def set_job(self, job_id: int, **fields: Any) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.tx() as c:
            c.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))

    def jobs(self, status: str | None = None, limit: int = 500) -> list[sqlite3.Row]:
        if status:
            return self.conn.execute(
                "SELECT * FROM jobs WHERE status=? ORDER BY score DESC NULLS LAST, id DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        return self.conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    def job(self, job_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()

    # ---- applications ----
    def create_application(self, job_id: int, cv_path: str, cover_path: str = "", answers: dict | None = None) -> int:
        with self.tx() as c:
            cur = c.execute(
                "INSERT INTO applications (job_id,cv_path,cover_path,answers_json,last_event_at) VALUES (?,?,?,?,?)",
                (job_id, cv_path, cover_path, json.dumps(answers or {}), now()),
            )
            return cur.lastrowid

    def set_application(self, app_id: int, **fields: Any) -> None:
        fields.setdefault("last_event_at", now())
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.tx() as c:
            c.execute(f"UPDATE applications SET {cols} WHERE id=?", (*fields.values(), app_id))

    def application_for_job(self, job_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM applications WHERE job_id=? ORDER BY id DESC LIMIT 1", (job_id,)
        ).fetchone()

    def open_applications(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT a.*, j.company, j.title, j.apply_url FROM applications a
               JOIN jobs j ON j.id=a.job_id
               WHERE a.status NOT IN ('prepared','approved','rejected','offer')"""
        ).fetchall()

    # ---- emails ----
    def email_seen(self, gmail_id: str) -> bool:
        return self.conn.execute("SELECT 1 FROM emails WHERE gmail_id=?", (gmail_id,)).fetchone() is not None

    def add_email(self, **f: Any) -> None:
        with self.tx() as c:
            c.execute(
                """INSERT OR IGNORE INTO emails (gmail_id,application_id,sender,subject,received_at,category,summary,action_needed)
                   VALUES (:gmail_id,:application_id,:sender,:subject,:received_at,:category,:summary,:action_needed)""",
                f,
            )
