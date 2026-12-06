import os, sys, pathlib, json
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
os.environ.update(JOBAGENT_NO_SCHEDULER="1", DASHBOARD_USER="u", DASHBOARD_PASSWORD="p", API_TOKEN="tok")
import base64, yaml, pytest

@pytest.fixture
def client(tmp_path, monkeypatch):
    cfg = yaml.safe_load(open(pathlib.Path(__file__).resolve().parent.parent / "config.example.yaml"))
    cfg["paths"]["db"] = str(tmp_path / "j.db")
    cp = tmp_path / "c.yaml"; cp.write_text(yaml.safe_dump(cfg)); monkeypatch.setenv("JOBAGENT_CONFIG", str(cp))
    from jobagent import server
    from jobagent.db import DB
    db = DB(cfg["paths"]["db"])
    jid, _ = db.upsert_job({"uid": "x:1", "source": "x", "title": "Senior Dev <b>", "company": "Acme", "url": "http://u", "location": "Africa"})
    db.set_job(jid, status="queued", score=88, eligible=1)
    return server.app.test_client()

B = {"Authorization": "Basic " + base64.b64encode(b"u:p").decode()}
T = {"Authorization": "Bearer tok"}

def test_auth(client):
    assert client.get("/healthz").status_code == 200
    assert client.get("/").status_code == 401
    assert client.get("/api/queue").status_code == 401
    assert client.get("/api/queue", headers={"Authorization": "Bearer nope"}).status_code == 401

def test_dashboard_escapes_and_lists(client):
    r = client.get("/", headers=B)
    assert r.status_code == 200 and b"Senior Dev &lt;b&gt;" in r.data and b"88" in r.data

def test_api_roundtrip(client):
    q = client.get("/api/queue", headers=T).get_json()
    assert q[0]["uid"] == "x:1"
    r = client.post("/api/application", headers=T, json={"uid": "x:1", "status": "submitted", "submitted_at": "2026-12-03T09:00:00"})
    assert r.status_code == 200
    assert client.get("/api/queue", headers=T).get_json() == []
    assert b"submitted" in client.get("/", headers=B).data
    assert client.post("/api/application", headers=T, json={"uid": "nope", "status": "skipped"}).status_code == 404

def test_pull(client, tmp_path, monkeypatch):
    from jobagent import sync
    from jobagent.db import DB
    import requests
    class R:  # route requests.get to the flask test client
        def __init__(s, resp): s.resp = resp
        def raise_for_status(s): pass
        def json(s): return s.resp.get_json()
    monkeypatch.setenv("JOBAGENT_URL", "http://srv"); monkeypatch.setenv("API_TOKEN", "tok")
    monkeypatch.setattr(requests, "get", lambda url, headers=None, timeout=0: R(client.get("/api/queue", headers=headers)))
    local = DB(str(tmp_path / "laptop.db"))
    assert sync.pull(local) == 1 and sync.pull(local) == 0
    assert local.jobs("queued")[0]["score"] == 88
