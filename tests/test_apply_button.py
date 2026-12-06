import os, sys, pathlib, re, json
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
os.environ.update(JOBAGENT_NO_SCHEDULER="1")
import pytest

H = {"X-Requested-With": "jobagent"}
PW = {"kab": "correct-horse-1", "wife": "correct-horse-2", "pa": "correct-horse-3"}


class FakeProc:
    def __init__(self, cmd, **kw): self.cmd, self.kw, self.done = cmd, kw, False
    def poll(self): return 0 if self.done else None


@pytest.fixture
def env(monkeypatch):
    from jobagent import users, server, ui
    from jobagent.config import workspace_config
    from jobagent.db import DB
    users.create_user("kab", PW["kab"], "admin"); users.create_user("wife", PW["wife"], "member")
    users.create_user("pa", PW["pa"], "reviewer", owner="kab")
    db = DB(workspace_config(users.workspaces_root() / "kab")["paths"]["db"])
    jid, _ = db.upsert_job({"uid": "x:1", "source": "x", "title": "Dev", "company": "Acme", "url": "https://x.com/1"})
    db.set_job(jid, status="queued", score=80)
    aid = db.create_application(jid, "", "")
    db.set_application(aid, cv_json=json.dumps({"name": "K", "experience": [], "skills": []}), cover_text="Dear team", status="prepared")
    master = workspace_config(users.workspaces_root() / "kab")["paths"]["cv_data"]
    pathlib.Path(master).write_text(json.dumps({"name": "K", "experience": []}))
    launched = []
    monkeypatch.setattr(ui.subprocess, "Popen", lambda cmd, **kw: launched.append(FakeProc(cmd, **kw)) or launched[-1])
    monkeypatch.setattr(ui, "_apply_procs", {})
    monkeypatch.setattr(ui, "_can_open_console", lambda: True)
    return server.app, db, jid, aid, launched


def login(app, user, **kw):
    c = app.test_client(**kw)
    tok = re.search(r'name="?csrf"? value="([0-9a-f]+)"', c.get("/login", **kw.get("req", {})).text).group(1)
    assert c.post("/login", data={"csrf": tok, "username": user, "password": PW[user]}).status_code == 302
    return c


def approve(db, aid):
    db.set_application(aid, status="approved")


def test_button_runs_the_apply_command_in_a_new_console(env):
    app, db, jid, aid, launched = env
    approve(db, aid)
    r = login(app, "kab").post(f"/job/{jid}/apply", headers=H, json={})
    assert r.status_code == 200 and "terminal" in r.get_json()["message"]
    assert len(launched) == 1
    cmd = launched[0].cmd
    assert cmd[1:] == ["-m", "jobagent", "--user", "kab", "apply", str(jid)] and cmd[0] == sys.executable
    assert launched[0].kw["creationflags"] == getattr(__import__("subprocess"), "CREATE_NEW_CONSOLE", 0)


def test_cv_must_be_approved_first(env):
    app, db, jid, aid, launched = env
    r = login(app, "kab").post(f"/job/{jid}/apply", headers=H, json={})
    assert r.status_code == 400 and "Approve" in r.get_json()["error"] and launched == []


def test_second_click_does_not_open_a_second_window_until_the_first_is_closed(env):
    app, db, jid, aid, launched = env
    approve(db, aid)
    c = login(app, "kab")
    assert c.post(f"/job/{jid}/apply", headers=H, json={}).status_code == 200
    assert c.post(f"/job/{jid}/apply", headers=H, json={}).status_code == 409 and len(launched) == 1
    launched[0].done = True
    assert c.post(f"/job/{jid}/apply", headers=H, json={}).status_code == 200 and len(launched) == 2


@pytest.mark.parametrize("hdr", [
    {"X-Forwarded-For": "203.0.113.9"}, {"CF-Connecting-IP": "203.0.113.9"}, {"Cf-Ray": "abc"}, {"X-Real-IP": "1.2.3.4"},
    {"Forwarded": "for=1.2.3.4"}, {"X-Forwarded-Host": "me.trycloudflare.com"},
])
def test_requests_through_a_tunnel_or_proxy_cannot_launch_anything(env, hdr):
    app, db, jid, aid, launched = env
    approve(db, aid)
    c = login(app, "kab")                                   # a logged-in admin, but arriving via the tunnel
    r = c.post(f"/job/{jid}/apply", headers={**H, **hdr}, json={})
    assert r.status_code == 403 and launched == []


@pytest.mark.parametrize("base,expected", [
    ("http://localhost:8010", True), ("http://127.0.0.1:8010", True), ("http://localhost", True), ("http://[::1]:8010", True),
    ("http://me.trycloudflare.com", False), ("https://evil.com:8010", False), ("http://localhost.evil.com:8010", False),
    ("http://127.0.0.1.evil.com", False), ("http://192.168.1.20:8010", False), ("http://0.0.0.0:8010", False),
])
def test_host_rule(env, base, expected):
    from jobagent import ui
    app = env[0]
    with app.test_request_context("/", base_url=base, environ_overrides={"REMOTE_ADDR": "127.0.0.1"}):
        assert ui._is_local_request() is expected


def test_non_loopback_peer_is_refused(env):
    app, db, jid, aid, launched = env
    approve(db, aid)
    c = login(app, "kab")
    r = c.post(f"/job/{jid}/apply", headers=H, json={}, environ_overrides={"REMOTE_ADDR": "192.168.1.50"})
    assert r.status_code == 403 and launched == []


def test_reviewer_and_anonymous_can_never_launch(env):
    app, db, jid, aid, launched = env
    approve(db, aid)
    assert login(app, "pa").post(f"/job/{jid}/apply", headers=H, json={}).status_code == 403
    assert app.test_client().post(f"/job/{jid}/apply", headers=H, json={}).status_code == 401
    assert login(app, "kab").post(f"/job/{jid}/apply", json={}).status_code == 403       # CSRF header missing
    assert launched == []


def test_another_person_cannot_launch_someone_elses_job(env):
    app, db, jid, aid, launched = env
    approve(db, aid)
    assert login(app, "wife").post(f"/job/{jid}/apply", headers=H, json={}).status_code == 404 and launched == []


def test_non_windows_gets_a_clear_message(env, monkeypatch):
    from jobagent import ui
    app, db, jid, aid, launched = env
    approve(db, aid)
    monkeypatch.setattr(ui, "_can_open_console", lambda: False)
    r = login(app, "kab").post(f"/job/{jid}/apply", headers=H, json={})
    assert r.status_code == 501 and launched == []


def test_button_only_shows_to_local_visitors_on_approved_jobs(env):
    app, db, jid, aid, launched = env
    c = login(app, "kab")
    assert "Fill the application on this PC" not in c.get(f"/job/{jid}").text                 # not approved yet
    approve(db, aid)
    assert "Fill the application on this PC" in c.get(f"/job/{jid}").text                     # local visitor
    tunnel = c.get(f"/job/{jid}", headers={"X-Forwarded-For": "1.2.3.4"}).text
    assert "Fill the application on this PC" not in tunnel and "use the PC where this app runs" in tunnel
    db.set_application(aid, status="submitted")
    assert "Fill the application on this PC" not in c.get(f"/job/{jid}").text
