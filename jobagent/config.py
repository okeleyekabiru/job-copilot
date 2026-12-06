from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent


def load_config(path: str | os.PathLike | None = None) -> dict[str, Any]:
    p = Path(path or os.environ.get("JOBAGENT_CONFIG") or ROOT / "config.yaml")
    if not p.exists():
        raise FileNotFoundError(
            f"{p} not found. Copy config.example.yaml to config.yaml and edit it."
        )
    cfg = yaml.safe_load(p.read_text()) or {}
    for key in ("paths", "output_dir"):
        pass
    # Resolve relative paths against the project root
    for k, v in cfg.get("paths", {}).items():
        if isinstance(v, str) and not os.path.isabs(v):
            cfg["paths"][k] = str(ROOT / v)
    for k in ("browser_profile_dir",):
        v = cfg.get("apply", {}).get(k)
        if v and not os.path.isabs(v):
            cfg["apply"][k] = str(ROOT / v)
    for k in ("credentials_file", "token_file"):
        v = cfg.get("email", {}).get(k)
        if v and not os.path.isabs(v):
            cfg["email"][k] = str(ROOT / v)
    return cfg


# ---- per-person workspaces (multi-user mode) ----
# Each person gets a folder holding their own config, CV, SQLite DB and output, so data is isolated by construction.
CANDIDATE_BLANK = ("full_name", "email", "phone", "location", "linkedin", "github", "website", "work_authorization",
                   "requires_sponsorship", "notice_period", "salary_expectation_usd", "willing_to_relocate",
                   "years_experience")


def blank_workspace_config() -> dict[str, Any]:
    """Defaults for a new person: shared search/eligibility rules, none of anyone's personal details."""
    cfg = yaml.safe_load((ROOT / "config.example.yaml").read_text()) or {}
    keep = {k: cfg.get("candidate", {}).get(k, "") for k in ("country", "timezone")}
    cfg["candidate"] = {**{k: "" for k in CANDIDATE_BLANK}, **keep, "standard_answers": {}}
    cfg["search"]["keywords"] = []
    return cfg


def workspace_config(ws: str | os.PathLike) -> dict[str, Any]:
    """Load a person's config and pin every file path inside their workspace folder."""
    ws = Path(ws)
    cfg = yaml.safe_load((ws / "config.yaml").read_text()) or {}
    cfg["paths"] = {"master_cv_docx": str(ws / "master_cv.docx"), "cv_data": str(ws / "cv_data.json"),
                    "output_dir": str(ws / "output"), "db": str(ws / "jobs.db")}
    cfg.setdefault("apply", {})["browser_profile_dir"] = str(ws / "browser_profile")
    cfg.setdefault("email", {}).update(credentials_file=str(ws / "google_credentials.json"),
                                       token_file=str(ws / "gmail_token.json"))
    cfg["_workspace"] = str(ws)
    return cfg
