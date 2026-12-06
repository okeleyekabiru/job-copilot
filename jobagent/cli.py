"""Command line: python -m jobagent <command>"""
from __future__ import annotations

import argparse
import json
import logging
import time

from rich.console import Console
from rich.table import Table

from . import apply as applymod, cv as cvmod, mailwatch, matcher, search, sync
from . import users
from .config import load_config, workspace_config
from .db import DB
from .llm import LLM

con = Console()


def _ctx(args):
    if getattr(args, "user", None):          # multi-user mode: act inside that person's workspace
        u = users.get(args.user)
        if not u:
            raise SystemExit(f"no such user: {args.user}")
        cfg = workspace_config(users.workspace_dir(u))
    else:
        cfg = load_config(args.config)
    return cfg, DB(cfg["paths"]["db"])


def cmd_import_cv(args):
    cfg, _ = _ctx(args)
    cv = cvmod.import_cv(cfg["paths"]["master_cv_docx"], cfg["paths"]["cv_data"], LLM(cfg))
    con.print(f"Imported -> {cfg['paths']['cv_data']}. [bold]Open it and check every bullet, date and number.[/]")
    con.print(f"{len(cv.get('experience', []))} roles, {sum(len(g['items']) for g in cv.get('skills', []))} skills.")


def cmd_search(args):
    cfg, db = _ctx(args)
    llm = LLM(cfg)
    s = search.run(cfg, db, llm, only=args.only)
    con.print("search:", s)
    m = matcher.run(cfg, db, llm, cvmod.load_cv(cfg["paths"]["cv_data"]))
    con.print("match:", m)
    cmd_queue(args)


def cmd_queue(args):
    cfg, db = _ctx(args)
    t = Table(title="Review queue (best first)")
    for c in ("id", "score", "title", "company", "location", "elig"):
        t.add_column(c)
    for j in db.jobs("queued"):
        t.add_row(str(j["id"]), str(j["score"]), j["title"][:50], j["company"][:25], j["location"][:30],
                  {1: "yes", 0: "no", None: "?"}[j["eligible"]])
    con.print(t)


def cmd_show(args):
    cfg, db = _ctx(args)
    j = db.job(args.id)
    con.print(f"[bold]{j['title']}[/] @ {j['company']}  ({j['location']})\n{j['url']}\n"
              f"eligibility: {j['eligibility_note']}\nscore {j['score']}: {j['score_note']}\n")
    con.print((j["description"] or "")[:2500])


def cmd_prepare(args):
    cfg, db = _ctx(args)
    llm = LLM(cfg)
    ids = args.ids or [j["id"] for j in db.jobs("queued")][: args.limit]
    for i in ids:
        app_id = applymod.prepare(cfg, db, llm, i)
        a = db.conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
        con.print(f"job {i}: CV -> {a['cv_path']}")


def cmd_apply(args):
    cfg, db = _ctx(args)
    llm = LLM(cfg)
    job = db.job(args.id)
    app = db.application_for_job(args.id)
    app_id = app["id"] if app else applymod.prepare(cfg, db, llm, args.id)
    applymod.review_session(cfg, db, llm, app_id)
    j, a = db.job(args.id), db.application_for_job(args.id)
    if sync.push_outcome(dict(j), dict(a) if a else None):
        con.print("[green]reported to server[/]")


def cmd_pull_approved(args):
    cfg, db = _ctx(args)
    got = sync.pull_approved(db, cfg["paths"]["output_dir"])
    for jid, name in got:
        con.print(f"local id [bold]{jid}[/]: {name}  ->  python -m jobagent apply {jid}")
    if not got:
        con.print("nothing new approved")


def cmd_ui(args):
    import os
    os.environ.update(JOBAGENT_LOCAL="1", JOBAGENT_NO_SCHEDULER="1")
    if args.config:
        os.environ["JOBAGENT_CONFIG"] = args.config
    from .server import app
    con.print(f"Review UI: http://127.0.0.1:{args.port}  (local only)")
    app.run(host="127.0.0.1", port=args.port, threaded=True)


def cmd_serve(args):
    """Multi-user app: login, per-person workspaces, daily scheduler. Put your tunnel in front of this port."""
    import os
    os.environ["JOBAGENT_SERVE"] = "1"
    if not users.account_mode():
        raise SystemExit("No accounts yet. Create the first one:  python -m jobagent adduser <name> --role admin")
    if not os.environ.get("ANTHROPIC_API_KEY"):
        con.print("[yellow]ANTHROPIC_API_KEY is not set: logins work, but search/scoring/CV tailoring will fail.[/]")
    from waitress import serve
    from .server import app, start_scheduler
    start_scheduler()
    con.print(f"Job Copilot: http://127.0.0.1:{args.port}   (point your tunnel at this; daily search runs while this is up)")
    serve(app, host="127.0.0.1", port=args.port, threads=6)


def _ask_password(args) -> str:
    import getpass
    pw = getpass.getpass("Password: ")
    if pw != getpass.getpass("Repeat: "):
        raise SystemExit("passwords differ")
    return pw


def cmd_adduser(args):
    try:
        u = users.create_user(args.name, _ask_password(args), args.role, args.owner)
        if args.import_legacy:
            if u["role"] == "reviewer":
                raise SystemExit("--import-legacy is for admin/member accounts")
            con.print("copied into workspace: " + ", ".join(users.import_legacy(u["username"])))
    except users.UserError as e:
        raise SystemExit(str(e))
    con.print(f"created {u['username']} ({u['role']})")


def cmd_passwd(args):
    try:
        users.set_password(args.name, _ask_password(args))
    except users.UserError as e:
        raise SystemExit(str(e))
    con.print("password changed; that person's existing sessions are signed out")


def cmd_users(args):
    t = Table(title="Users")
    for c in ("user", "role", "reviews for", "state"):
        t.add_column(c)
    for u in users.list_users():
        t.add_row(u["username"], u["role"], u["owner"] or "", "disabled" if u["disabled"] else "active")
    con.print(t)


def cmd_pull(args):
    cfg, db = _ctx(args)
    con.print(f"{sync.pull(db)} new job(s) pulled from the server")
    cmd_queue(args)


def cmd_mail(args):
    cfg, db = _ctx(args)
    llm = LLM(cfg)
    while True:
        evs = mailwatch.run_once(cfg, db, llm)
        for e in evs:
            con.print(f"[bold]{e['company']}[/] {e['category']}: {e['summary']}"
                      + (f"\n   [yellow]ACTION:[/] {e['action']}" if e["action"] else ""))
        if not evs:
            con.print("no new application emails")
        g = mailwatch.mark_ghosted(db)
        if g:
            con.print(f"{g} application(s) marked ghosted (no reply in 21 days)")
        if not args.watch:
            break
        time.sleep(cfg["email"].get("poll_every_minutes", 15) * 60)


def cmd_status(args):
    cfg, db = _ctx(args)
    t = Table(title="Applications")
    for c in ("app", "company", "role", "status", "last event"):
        t.add_column(c)
    for a in db.conn.execute("SELECT a.*, j.company, j.title FROM applications a JOIN jobs j ON j.id=a.job_id ORDER BY a.id DESC"):
        t.add_row(str(a["id"]), a["company"][:25], a["title"][:45], a["status"], a["last_event_at"][:16])
    con.print(t)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="jobagent")
    ap.add_argument("--config", default=None)
    ap.add_argument("--user", default=None, help="act inside this account's workspace (multi-user mode)")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("serve", help="multi-user app (login, daily search); point your tunnel here"); p.add_argument("--port", type=int, default=8010); p.set_defaults(fn=cmd_serve)
    p = sub.add_parser("adduser", help="create an account (prompts for the password)"); p.add_argument("name")
    p.add_argument("--role", choices=users.ROLES, default="member"); p.add_argument("--owner", help="for reviewers: whose workspace")
    p.add_argument("--import-legacy", action="store_true", help="copy the old single-user config/CV/DB into this account"); p.set_defaults(fn=cmd_adduser)
    p = sub.add_parser("passwd", help="reset someone's password"); p.add_argument("name"); p.set_defaults(fn=cmd_passwd)
    sub.add_parser("users", help="list accounts").set_defaults(fn=cmd_users)
    sub.add_parser("import-cv", help="parse master_cv.docx into structured data").set_defaults(fn=cmd_import_cv)
    p = sub.add_parser("search", help="crawl, filter, score, queue"); p.add_argument("--only", nargs="*"); p.set_defaults(fn=cmd_search)
    sub.add_parser("pull", help="fetch the server's review queue").set_defaults(fn=cmd_pull)
    sub.add_parser("pull-approved", help="download CVs you approved in the web UI").set_defaults(fn=cmd_pull_approved)
    p = sub.add_parser("ui", help="open the review UI locally"); p.add_argument("--port", type=int, default=8000); p.set_defaults(fn=cmd_ui)
    sub.add_parser("queue", help="show review queue").set_defaults(fn=cmd_queue)
    p = sub.add_parser("show"); p.add_argument("id", type=int); p.set_defaults(fn=cmd_show)
    p = sub.add_parser("prepare", help="tailor CVs for queued jobs"); p.add_argument("ids", nargs="*", type=int); p.add_argument("--limit", type=int, default=5); p.set_defaults(fn=cmd_prepare)
    p = sub.add_parser("apply", help="open the form pre-filled; you submit"); p.add_argument("id", type=int); p.set_defaults(fn=cmd_apply)
    p = sub.add_parser("mail", help="check Gmail for replies"); p.add_argument("--watch", action="store_true"); p.set_defaults(fn=cmd_mail)
    sub.add_parser("status", help="application pipeline").set_defaults(fn=cmd_status)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(name)s: %(message)s")
    args.fn(args)


if __name__ == "__main__":
    main()
