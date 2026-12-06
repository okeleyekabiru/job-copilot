"""Accounts. Each person gets an isolated workspace folder (own DB, CV, config).

Roles: admin (everything, manages users) | member (own workspace) | reviewer (acts inside an owner's workspace:
review/edit/approve CVs only, no settings, no search runs, no API token).
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml
from werkzeug.security import check_password_hash, generate_password_hash

from .config import ROOT, blank_workspace_config

ROLES = ("admin", "member", "reviewer")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,31}$")
MIN_PASSWORD = 10
MAX_FAILS, LOCK_MINUTES = 5, 15
_DUMMY = generate_password_hash("not-a-real-password")   # keeps login timing the same for unknown users

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    pw_hash TEXT NOT NULL,
    role TEXT NOT NULL,
    owner TEXT,                       -- reviewers: whose workspace they work in
    token_hash TEXT,                  -- sha256 of the API token (shown once)
    disabled INTEGER NOT NULL DEFAULT 0,
    fails INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_users_token ON users(token_hash);
"""


class UserError(ValueError):
    pass


def users_db_path() -> Path:
    return Path(os.environ.get("JOBAGENT_USERS_DB") or ROOT / "data" / "users.db")


def workspaces_root() -> Path:
    return users_db_path().parent / "workspaces"


def _conn() -> sqlite3.Connection:
    p = users_db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


def _now() -> datetime:
    return datetime.now(timezone.utc)


def account_mode() -> bool:
    """Accounts are on as soon as one user exists. Until then the legacy single-user behaviour applies."""
    if not users_db_path().exists():
        return False
    with closing(_conn()) as c:
        return c.execute("SELECT count(*) FROM users").fetchone()[0] > 0


def get(username: str | None) -> sqlite3.Row | None:
    if not username:
        return None
    with closing(_conn()) as c:
        return c.execute("SELECT * FROM users WHERE username=?", (username.strip().lower(),)).fetchone()


def list_users() -> list[sqlite3.Row]:
    with closing(_conn()) as c:
        return c.execute("SELECT * FROM users ORDER BY id").fetchall()


def _check_password(pw: str) -> None:
    if len(pw) < MIN_PASSWORD:
        raise UserError(f"Password must be at least {MIN_PASSWORD} characters.")
    if len(pw) > 200:
        raise UserError("Password too long.")


def create_user(username: str, password: str, role: str = "member", owner: str | None = None) -> sqlite3.Row:
    username = (username or "").strip().lower()
    if not NAME_RE.match(username):
        raise UserError("Username: 2-32 chars, lowercase letters, digits, . _ - (must start with a letter or digit).")
    if role not in ROLES:
        raise UserError(f"Role must be one of {', '.join(ROLES)}.")
    _check_password(password)
    if role == "reviewer":
        o = get(owner)
        if not o or o["role"] == "reviewer":
            raise UserError("A reviewer needs an owner: an existing admin or member account.")
        owner = o["username"]
    else:
        owner = None
    if get(username):
        raise UserError("That username is taken.")
    with closing(_conn()) as c:
        c.execute("INSERT INTO users (username,pw_hash,role,owner,created) VALUES (?,?,?,?,?)",
                  (username, generate_password_hash(password), role, owner, _now().isoformat(timespec="seconds")))
        c.commit()
    if role != "reviewer":
        ensure_workspace(username)
    return get(username)


def set_password(username: str, password: str) -> None:
    _check_password(password)
    with closing(_conn()) as c:
        n = c.execute("UPDATE users SET pw_hash=?, fails=0, locked_until=NULL WHERE username=?",
                      (generate_password_hash(password), username.strip().lower())).rowcount
        c.commit()
    if not n:
        raise UserError("No such user.")


def set_disabled(username: str, disabled: bool) -> None:
    with closing(_conn()) as c:
        c.execute("UPDATE users SET disabled=? WHERE username=?", (1 if disabled else 0, username.strip().lower()))
        c.commit()


def last_admin(username: str) -> bool:
    u = get(username)
    if not u or u["role"] != "admin":
        return False
    with closing(_conn()) as c:
        return c.execute("SELECT count(*) FROM users WHERE role='admin' AND disabled=0 AND username!=?",
                         (u["username"],)).fetchone()[0] == 0


def verify(username: str, password: str) -> sqlite3.Row | None:
    """Return the user on success. Same None for unknown, disabled, locked or wrong password."""
    u = get(username)
    if not u or u["disabled"]:
        check_password_hash(_DUMMY, password or "")
        return None
    if u["locked_until"] and datetime.fromisoformat(u["locked_until"]) > _now():
        check_password_hash(_DUMMY, password or "")
        return None
    with closing(_conn()) as c:
        if check_password_hash(u["pw_hash"], password or ""):
            c.execute("UPDATE users SET fails=0, locked_until=NULL WHERE id=?", (u["id"],))
            c.commit()
            return get(u["username"])
        fails = u["fails"] + 1
        lock = (_now() + timedelta(minutes=LOCK_MINUTES)).isoformat() if fails >= MAX_FAILS else None
        c.execute("UPDATE users SET fails=?, locked_until=? WHERE id=?", (0 if lock else fails, lock, u["id"]))
        c.commit()
    return None


def pw_stamp(u: sqlite3.Row) -> str:
    """Changes whenever the password does, so a reset logs out existing sessions."""
    return hashlib.sha256(u["pw_hash"].encode()).hexdigest()[:16]


# ---- API tokens (for the laptop apply helper) ----
def new_api_token(username: str) -> str:
    u = get(username)
    if not u or u["role"] == "reviewer":
        raise UserError("Reviewers cannot have API tokens.")
    tok = secrets.token_urlsafe(32)
    with closing(_conn()) as c:
        c.execute("UPDATE users SET token_hash=? WHERE id=?", (hashlib.sha256(tok.encode()).hexdigest(), u["id"]))
        c.commit()
    return tok


def user_by_token(tok: str) -> sqlite3.Row | None:
    if not tok:
        return None
    with closing(_conn()) as c:
        return c.execute("SELECT * FROM users WHERE token_hash=?", (hashlib.sha256(tok.encode()).hexdigest(),)).fetchone()


# ---- workspaces ----
def workspace_dir(u: sqlite3.Row) -> Path:
    """Reviewers share their owner's workspace; everyone else has their own."""
    name = u["owner"] if u["role"] == "reviewer" else u["username"]
    ws = workspaces_root() / name
    if not NAME_RE.match(name or ""):
        raise UserError("bad workspace name")
    return ws


def ensure_workspace(username: str) -> Path:
    ws = workspaces_root() / username
    ws.mkdir(parents=True, exist_ok=True)
    if not (ws / "config.yaml").exists():
        (ws / "config.yaml").write_text(yaml.safe_dump(blank_workspace_config(), sort_keys=False, allow_unicode=True))
    return ws


def import_legacy(username: str) -> list[str]:
    """Copy the pre-accounts single-user files (config.yaml, CV, DB, Gmail files) into a workspace."""
    ws = ensure_workspace(username)
    copied = []
    for src, dst in (("config.yaml", "config.yaml"), ("data/cv_data.json", "cv_data.json"),
                     ("data/master_cv.docx", "master_cv.docx"), ("data/jobs.db", "jobs.db"),
                     ("data/google_credentials.json", "google_credentials.json"),
                     ("data/gmail_token.json", "gmail_token.json")):
        s = ROOT / src
        if s.exists():
            shutil.copy2(s, ws / dst)
            copied.append(dst)
    return copied
