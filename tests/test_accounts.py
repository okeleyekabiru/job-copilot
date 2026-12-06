import os, sys, pathlib, re, json
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
os.environ.update(JOBAGENT_NO_SCHEDULER="1")
import pytest, yaml

H = {"X-Requested-With": "jobagent"}
PW = {"kab": "correct-horse-1", "wife": "correct-horse-2", "pa": "correct-horse-3"}


def _job(db, uid, title, status="queued"):
    jid, _ = db.upsert_job({"uid": uid, "source": "x", "title": title, "company": "Acme", "url": "http://u", "location": "Africa"})
    db.set_job(jid, status=status, score=88, eligible=1)
    return jid


@pytest.fixture
def env(tmp_path, monkeypatch):
    from jobagent import users, server
    from jobagent.config import workspace_config
    from jobagent.db import DB
    users.create_user("kab", PW["kab"], "admin")
    users.create_user("wife", PW["wife"], "member")
    users.create_user("pa", PW["pa"], "reviewer", owner="kab")
    dbs = {n: DB(workspace_config(users.workspaces_root() / n)["paths"]["db"]) for n in ("kab", "wife")}
    _job(dbs["kab"], "x:1", "Kab Secret Job")
    kab2 = _job(dbs["kab"], "x:2", "Kab Second Job")
    _job(dbs["wife"], "y:1", "Wife Own Job")
    return server.app, dbs, kab2


def login(app, user, pw=None):
    c = app.test_client()
    tok = re.search(r'name="?csrf"? value="([0-9a-f]+)"', c.get("/login").text).group(1)
    r = c.post("/login", data={"csrf": tok, "username": user, "password": pw or PW[user]})
    return c, r


def test_everything_needs_login_even_with_local_flag(env, monkeypatch):
    app, _, _ = env
    monkeypatch.setenv("JOBAGENT_LOCAL", "1")           # the old "local = no auth" shortcut must be dead
    c = app.test_client()
    assert c.get("/healthz").status_code == 200
    for path in ("/", "/job/1", "/settings", "/admin/users", "/account"):
        r = c.get(path)
        assert r.status_code == 302 and r.headers["Location"].endswith("/login"), path
    assert c.post("/job/1/skip", headers=H, json={}).status_code == 401
    assert c.get("/api/queue").status_code == 401
    assert c.get("/api/queue", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_login_flow_and_csrf(env):
    app, _, _ = env
    c, r = login(app, "kab")
    assert r.status_code == 302 and c.get("/").status_code == 200
    c2 = app.test_client()
    assert c2.post("/login", data={"username": "kab", "password": PW["kab"]}).status_code == 400   # no csrf token
    assert login(app, "kab", "wrong-password")[1].status_code == 401
    assert login(app, "nobody", "whatever-123")[1].status_code == 401
    assert c.post("/job/1/skip", json={}).status_code == 403            # mutating call without X-Requested-With


def test_login_survives_favicon_and_reloads(env):
    """Browsers fetch /favicon.ico after the page loads and users reload; neither may invalidate the form on screen."""
    app, _, _ = env
    c = app.test_client()
    tok = re.search(r'name="?csrf"? value="([0-9a-f]+)"', c.get("/login").text).group(1)
    assert c.get("/favicon.ico").status_code == 204
    assert re.search(r'name="?csrf"? value="([0-9a-f]+)"', c.get("/login").text).group(1) == tok
    assert c.post("/login", data={"csrf": tok, "username": "kab", "password": PW["kab"]}).status_code == 302


def test_lockout_after_repeated_failures(env):
    app, _, _ = env
    for _ in range(5):
        assert login(app, "wife", "wrong-password")[1].status_code == 401
    assert login(app, "wife")[1].status_code == 401                     # correct password is refused while locked


def test_data_is_isolated_between_people(env):
    app, dbs, kab2 = env
    wife, _ = login(app, "wife")
    page = wife.get("/").text
    assert "Wife Own Job" in page and "Kab" not in page
    assert wife.get(f"/job/{kab2}").status_code == 404                  # an id that exists only in Kab's workspace
    assert wife.post(f"/job/{kab2}/skip", headers=H, json={}).status_code == 404
    assert dbs["kab"].job(kab2)["status"] == "queued"
    kab, _ = login(app, "kab")
    assert "Kab Secret Job" in kab.get("/").text and "Wife Own Job" not in kab.get("/").text


def test_reviewer_sees_owners_jobs_but_nothing_else(env):
    app, dbs, kab2 = env
    pa, _ = login(app, "pa")
    assert "Kab Secret Job" in pa.get("/").text and "Wife Own Job" not in pa.get("/").text
    assert pa.get(f"/job/{kab2}").status_code == 200
    for path in ("/settings", "/admin/users"):
        assert pa.get(path).status_code == 403
    assert pa.post("/run/search", headers=H, json={}).status_code == 403
    assert pa.post("/settings", headers=H, json={"candidate.full_name": "x"}).status_code == 403
    assert pa.post("/settings/token", headers=H, json={}).status_code == 403
    assert pa.get("/api/queue").status_code == 401
    assert pa.post(f"/job/{kab2}/skip", headers=H, json={}).status_code == 200      # review actions are allowed
    assert dbs["kab"].job(kab2)["status"] == "skipped"


def test_admin_only_pages_and_user_creation(env):
    app, _, _ = env
    wife, _ = login(app, "wife")
    assert wife.get("/admin/users").status_code == 403
    assert wife.post("/admin/users", headers=H, json={"username": "x1", "password": "long-enough-pw"}).status_code == 403
    kab, _ = login(app, "kab")
    assert kab.get("/admin/users").status_code == 200
    assert kab.post("/admin/users", headers=H, json={"username": "newbie", "password": "short"}).status_code == 400
    assert kab.post("/admin/users", headers=H, json={"username": "Bad Name!", "password": "long-enough-pw"}).status_code == 400
    assert kab.post("/admin/users", headers=H, json={"username": "r2", "password": "long-enough-pw", "role": "reviewer", "owner": "ghost"}).status_code == 400
    assert kab.post("/admin/users", headers=H, json={"username": "newbie", "password": "long-enough-pw"}).status_code == 200
    assert kab.post("/admin/users/kab/disable", headers=H, json={"disabled": True}).status_code == 400   # last admin


def test_password_reset_and_disable_end_existing_sessions(env):
    app, _, _ = env
    wife, _ = login(app, "wife")
    kab, _ = login(app, "kab")
    assert wife.get("/").status_code == 200
    assert kab.post("/admin/users/wife/password", headers=H, json={"password": "brand-new-pass-1"}).status_code == 200
    assert wife.get("/").status_code == 302
    wife2, _ = login(app, "wife", "brand-new-pass-1")
    assert wife2.get("/").status_code == 200
    kab.post("/admin/users/wife/disable", headers=H, json={"disabled": True})
    assert wife2.get("/").status_code == 302


def test_settings_are_whitelisted_validated_and_per_person(env):
    from jobagent import users
    app, _, _ = env
    wife, _ = login(app, "wife")
    ok = {"candidate.full_name": "Wife Name", "candidate.timezone": "Africa/Lagos", "search.keywords": "python\n  data engineer \n",
          "search.min_posted_days": "45", "standard_answers": "Gender: Female\nNotice: 1 month",
          "paths.db": "/etc/passwd", "llm.model": "evil", "email.token_file": "/x"}   # last three are not editable
    assert wife.post("/settings", headers=H, json=ok).status_code == 200
    saved = yaml.safe_load((users.workspaces_root() / "wife" / "config.yaml").read_text())
    assert saved["candidate"]["full_name"] == "Wife Name" and saved["search"]["keywords"] == ["python", "data engineer"]
    assert saved["search"]["min_posted_days"] == 45 and saved["candidate"]["standard_answers"]["Gender"] == "Female"
    assert "passwd" not in json.dumps(saved) and saved["llm"]["model"] != "evil"
    other = yaml.safe_load((users.workspaces_root() / "kab" / "config.yaml").read_text())
    assert other["candidate"]["full_name"] != "Wife Name"
    for bad in ({"candidate.timezone": "Mars/Base"}, {"candidate.linkedin": "javascript:alert(1)"}, {"candidate.email": "nope"},
                {"search.min_posted_days": "0"}, {"matching.min_score_to_queue": "abc"}, {"search.greenhouse_boards": "ok\nbad slug!"},
                {"standard_answers": "no colon here"}):
        assert wife.post("/settings", headers=H, json=bad).status_code == 400, bad
    assert "Wife Name" in wife.get("/settings").text


def test_settings_page_escapes_values(env):
    from jobagent import users
    app, _, _ = env
    ws = users.workspaces_root() / "wife" / "config.yaml"
    cfg = yaml.safe_load(ws.read_text()); cfg["candidate"]["full_name"] = '"><script>alert(1)</script>'
    ws.write_text(yaml.safe_dump(cfg))
    wife, _ = login(app, "wife")
    assert "<script>alert(1)</script>" not in wife.get("/settings").text


def test_api_token_maps_to_that_persons_workspace(env):
    app, _, _ = env
    kab, _ = login(app, "kab"); wife, _ = login(app, "wife")
    tk = kab.post("/settings/token", headers=H, json={}).get_json()["token"]
    tw = wife.post("/settings/token", headers=H, json={}).get_json()["token"]
    assert {j["title"] for j in app.test_client().get("/api/queue", headers={"Authorization": f"Bearer {tk}"}).get_json()} == {"Kab Secret Job", "Kab Second Job"}
    assert [j["title"] for j in app.test_client().get("/api/queue", headers={"Authorization": f"Bearer {tw}"}).get_json()] == ["Wife Own Job"]
    tk2 = kab.post("/settings/token", headers=H, json={}).get_json()["token"]
    assert app.test_client().get("/api/queue", headers={"Authorization": f"Bearer {tk}"}).status_code == 401   # old token revoked
    assert app.test_client().get("/api/queue", headers={"Authorization": f"Bearer {tk2}"}).status_code == 200


def test_cv_upload_and_run_search_guard(env, monkeypatch):
    from jobagent import server, accounts, users
    app, _, _ = env
    started = []
    monkeypatch.setattr(server, "run_search", lambda cfg=None: started.append(cfg["_workspace"]))
    wife, _ = login(app, "wife")
    assert wife.post("/run/search", headers=H, json={}).status_code == 400          # no CV yet
    bad = wife.post("/settings/cv", headers=H, data={"file": (__import__("io").BytesIO(b"not a zip"), "cv.docx")})
    assert bad.status_code == 400
    assert wife.post("/settings/cv", headers=H, data={"file": (__import__("io").BytesIO(b"PK\x03\x04x"), "cv.txt")}).status_code == 400
    assert wife.post("/settings/cv", headers=H, data={"file": (__import__("io").BytesIO(b"PK\x03\x04x"), "cv.docx")}).status_code == 200
    ws = users.workspaces_root() / "wife"
    assert (ws / "master_cv.docx").exists() and not (users.workspaces_root() / "kab" / "master_cv.docx").exists()
    monkeypatch.setattr(accounts.cvmod, "import_cv", lambda d, o, llm: pathlib.Path(o).write_text(json.dumps({"name": "W", "experience": []})))
    monkeypatch.setattr(accounts, "_llm", lambda cfg: None)
    assert wife.post("/settings/cv/import", headers=H, json={}).status_code == 200
    assert wife.post("/run/search", headers=H, json={}).status_code == 202
    import time; time.sleep(0.3)
    assert started == [str(ws)]                                                      # ran in Wife's workspace, not Kab's


def test_scheduler_covers_members_and_admins_not_reviewers_or_disabled(env):
    from jobagent import server, users
    app, _, _ = env
    assert [n for n, _ in server._scheduled()] == ["kab", "wife"]
    users.set_disabled("wife", True)
    assert [n for n, _ in server._scheduled()] == ["kab"]


def test_no_user_context_fails_closed(env):
    from jobagent import accounts
    with pytest.raises(RuntimeError):
        accounts.request_cfg()          # a stray thread must never fall back to the legacy single-user config


def test_daily_ai_call_cap(env, monkeypatch):
    from jobagent import users
    from jobagent.config import workspace_config
    from jobagent.llm import LLM
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    cfg = workspace_config(users.workspaces_root() / "wife")
    cfg["llm"]["daily_call_cap"] = 2
    llm = LLM(cfg)
    class Msg: content = []
    llm.client = type("C", (), {"messages": type("M", (), {"create": staticmethod(lambda **k: Msg)})})()
    llm.text("s", "u"); llm.text("s", "u")
    with pytest.raises(RuntimeError, match="Daily AI call limit"):
        llm.text("s", "u")
    kab_cfg = workspace_config(users.workspaces_root() / "kab")
    kab_cfg["llm"]["daily_call_cap"] = 2
    LLM(kab_cfg)._charge()               # Kab's counter is separate from Wife's
