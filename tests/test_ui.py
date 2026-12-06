import os, sys, pathlib, json, base64
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
os.environ.update(JOBAGENT_NO_SCHEDULER="1", DASHBOARD_USER="u", DASHBOARD_PASSWORD="p", API_TOKEN="tok")
import yaml, pytest

MASTER = {"name": "Kabiru", "headline": "Backend", "summary": "Engineer", "contact": {"email": "k@x.com"},
          "skills": [{"group": "Lang", "items": ["Java", "C#"]}],
          "experience": [{"company": "FNZ", "title": "Engineer", "location": "", "start": "2019-01", "end": "2021-06",
                          "bullets": ["Cut batch time by 40%", "Built Java services"]}],
          "education": [], "certifications": [], "projects": []}
B = {"Authorization": "Basic " + base64.b64encode(b"u:p").decode(), "X-Requested-With": "jobagent"}
T = {"Authorization": "Bearer tok"}

class FakeLLM:
    def json(self, system, prompt, **k):
        if "INSTRUCTION FROM USER" in prompt:
            ins = prompt.split("INSTRUCTION FROM USER:")[1].strip()
            cv = json.loads(prompt.split("CURRENT TAILORED CV:\n")[1].split("\n\nJOB:")[0])
            if "invent" in ins:
                cv["experience"][0]["bullets"].append("Cut costs by 99%")
            else:
                cv["summary"] = "Shorter summary"
            return {**cv, "changes": ["did it"]}
        return {**MASTER, "headline": "Tailored", "changes": ["headline"]}
    def text(self, system, user, **k):
        return "Dear team, " + ("REVISED" if "INSTRUCTION" in user else "hello") + "."

@pytest.fixture
def env(tmp_path, monkeypatch):
    cfg = yaml.safe_load(open(pathlib.Path(__file__).resolve().parent.parent / "config.example.yaml"))
    cfg["paths"].update(db=str(tmp_path / "j.db"), cv_data=str(tmp_path / "cv.json"), output_dir=str(tmp_path / "out"))
    (tmp_path / "cv.json").write_text(json.dumps(MASTER))
    cp = tmp_path / "c.yaml"; cp.write_text(yaml.safe_dump(cfg)); monkeypatch.setenv("JOBAGENT_CONFIG", str(cp))
    from jobagent import server, ui
    from jobagent.db import DB
    monkeypatch.setattr(ui, "_llm", lambda cfg: FakeLLM())
    db = DB(cfg["paths"]["db"])
    jid, _ = db.upsert_job({"uid": "x:1", "source": "x", "title": "Dev <script>", "company": "Acme", "url": "http://u",
                            "location": "Africa", "description": "Build <b>stuff</b>"})
    db.set_job(jid, status="queued", score=88, eligible=1, score_note=json.dumps({"must_have_keywords": ["Java"], "gaps": ["Go"]}))
    return server.app.test_client(), jid, db

def post(c, path, body=None, headers=B):
    return c.post(path, json=body or {}, headers=headers)

def test_csrf_and_auth(env):
    c, jid, _ = env
    assert c.post(f"/job/{jid}/skip", json={}, headers={"X-Requested-With": "jobagent"}).status_code == 401
    noheader = {k: v for k, v in B.items() if k != "X-Requested-With"}
    assert c.post(f"/job/{jid}/skip", json={}, headers=noheader).status_code == 403

def test_page_escapes_and_generate_flow(env):
    c, jid, db = env
    r = c.get(f"/job/{jid}", headers=B)
    assert r.status_code == 200 and b"Generate tailored CV" in r.data and b"<script>" not in r.data.replace(b"<script>\nconst", b"")
    assert post(c, f"/job/{jid}/generate").status_code == 200
    r = c.get(f"/job/{jid}", headers=B)
    assert b"Tailored" in r.data and b"Approve for applying" in r.data and b"match your master CV" in r.data

def test_manual_edit_flags_and_locks(env):
    c, jid, db = env
    post(c, f"/job/{jid}/generate")
    cv = json.loads(db.application_for_job(jid)["cv_json"])
    cv["experience"][0]["title"] = "CEO"            # must be ignored
    cv["experience"][0]["bullets"] = ["Cut batch time by 75%"]  # flagged, but allowed
    r = post(c, f"/job/{jid}/save", {"cv": cv, "cover": "my letter"})
    assert r.status_code == 200 and any("75" in p for p in r.get_json()["problems"])
    saved = json.loads(db.application_for_job(jid)["cv_json"])
    assert saved["experience"][0]["title"] == "Engineer"
    assert b"Not in your master" in c.get(f"/job/{jid}", headers=B).data or b"Check before approving" in c.get(f"/job/{jid}", headers=B).data

def test_ai_edit_accept_and_reject(env):
    c, jid, db = env
    post(c, f"/job/{jid}/generate")
    r = post(c, f"/job/{jid}/ai", {"instruction": "make summary shorter", "target": "cv"})
    assert r.status_code == 200 and json.loads(db.application_for_job(jid)["cv_json"])["summary"] == "Shorter summary"
    r = post(c, f"/job/{jid}/ai", {"instruction": "invent a big win", "target": "cv"})
    assert r.status_code == 422 and "master CV" in r.get_json()["error"]
    assert "99" not in db.application_for_job(jid)["cv_json"]
    r = post(c, f"/job/{jid}/ai", {"instruction": "shorter", "target": "cover", "cover": "x"})
    assert r.status_code == 200 and "REVISED" in db.application_for_job(jid)["cover_text"]

def test_approve_then_api_and_edit_resets(env, tmp_path):
    c, jid, db = env
    post(c, f"/job/{jid}/generate")
    assert post(c, f"/job/{jid}/approve").status_code == 200
    assert db.job(jid)["status"] == "approved"
    appr = c.get("/api/approved", headers=T).get_json()
    assert appr[0]["uid"] == "x:1"
    f = c.get(f"/api/application/{appr[0]['app_id']}/file/cv", headers=T)
    assert f.status_code == 200 and len(f.data) > 1000
    assert c.get(f"/job/{jid}/cv.docx", headers=B).status_code == 200
    # editing after approval requires re-approval
    cv = json.loads(db.application_for_job(jid)["cv_json"])
    post(c, f"/job/{jid}/save", {"cv": cv, "cover": "edited"})
    assert db.application_for_job(jid)["status"] == "prepared" and db.job(jid)["status"] == "prepared"
    assert c.get("/api/approved", headers=T).get_json() == []

def test_pull_approved(env, tmp_path, monkeypatch):
    c, jid, db = env
    post(c, f"/job/{jid}/generate"); post(c, f"/job/{jid}/approve")
    from jobagent import sync
    from jobagent.db import DB
    import requests
    class R:
        def __init__(s, resp): s.resp = resp; s.ok = resp.status_code == 200; s.content = resp.data
        def raise_for_status(s): pass
        def json(s): return s.resp.get_json()
    def fake_get(url, headers=None, timeout=0):
        return R(c.get(url.replace("http://srv", ""), headers=headers))
    monkeypatch.setenv("JOBAGENT_URL", "http://srv"); monkeypatch.setenv("API_TOKEN", "tok")
    monkeypatch.setattr(requests, "get", fake_get)
    local = DB(str(tmp_path / "laptop.db"))
    got = sync.pull_approved(local, str(tmp_path / "lap_out"))
    assert len(got) == 1 and sync.pull_approved(local, str(tmp_path / "lap_out")) == []
    app = local.application_for_job(got[0][0])
    assert pathlib.Path(app["cv_path"]).exists() and pathlib.Path(app["cover_path"]).read_text().startswith("Dear")
