import os, sys, pathlib, re, json
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
os.environ.update(JOBAGENT_NO_SCHEDULER="1")
import pytest, requests

from jobagent import addjob
from jobagent.addjob import AddJobError

H = {"X-Requested-With": "jobagent"}

JOB_PAGE = """<html><head><title>Careers</title><script type="application/ld+json">
{"@context":"https://schema.org","@type":"JobPosting","title":"Head of Engineering","datePosted":"2026-12-01",
 "hiringOrganization":{"@type":"Organization","name":"MCOPA"},
 "jobLocation":{"@type":"Place","address":{"@type":"PostalAddress","addressLocality":"Lagos","addressCountry":"NG"}},
 "baseSalary":{"@type":"MonetaryAmount","currency":"USD","value":{"minValue":4000,"maxValue":6000}},
 "description":"<p>Lead our <b>payments</b> platform team. Requirements: 8+ years of backend experience, Java, PostgreSQL.</p>"}
</script></head><body>hi</body></html>"""


# ---------- parsing ----------
def test_parse_structured_job():
    j = addjob.parse_job(JOB_PAGE)
    assert j["structured"] and j["title"] == "Head of Engineering" and j["company"] == "MCOPA"
    assert j["location"] == "Lagos, NG" and "payments platform" in j["description"] and "<b>" not in j["description"]
    assert j["salary"] == "USD 4000-6000" and j["posted_at"] == "2026-12-01"


def test_parse_graph_and_remote_flag():
    page = ('<script type="application/ld+json">{"@graph":[{"@type":"WebSite"},{"@type":["JobPosting"],"title":"Dev",'
            '"hiringOrganization":"Acme","jobLocationType":"TELECOMMUTE","applicantLocationRequirements":{"name":"Nigeria"},"description":"x"}]}</script>')
    j = addjob.parse_job(page)
    assert j["title"] == "Dev" and j["company"] == "Acme" and j["location"] == "Remote - Nigeria"


def test_parse_fallback_without_structured_data():
    j = addjob.parse_job('<title>Dev at Acme</title><meta property="og:site_name" content="Acme"><nav>menu</nav><p>Build things</p>')
    assert not j["structured"] and (j["title"], j["company"]) == ("Dev", "Acme") and "menu" not in j["description"]


def test_fallback_does_not_mistake_the_job_board_for_the_employer_and_finds_the_main_text():
    prose = "We are hiring a strategist to lead client planning across our Lagos office and manage a small team. " * 3
    page = (f'<title>Business Strategy Manager Job at CentrespreadGrey | Jobgurus</title><meta property="og:site_name" content="Jobgurus Services">'
            f'<div>Jobs</div><div>Job Seekers</div><div>Register</div><div>Sign in</div><div>Accounting</div><div>Advertising</div>'
            f'<div><p>{prose}</p><ul><li>Plan campaigns</li><li>{prose}</li></ul></div><div>Similar jobs</div><div>Cookie policy</div>')
    j = addjob.parse_job(page)
    assert (j["title"], j["company"]) == ("Business Strategy Manager", "CentrespreadGrey")
    assert "lead client planning" in j["description"] and "Job Seekers" not in j["description"] and "Cookie policy" not in j["description"]
    assert addjob.parse_job("<title>Careers | Acme</title>")["company"] == ""                     # never guess from the site name


def test_broken_json_ld_is_ignored():
    assert not addjob.parse_job('<script type="application/ld+json">{nope</script><title>T</title>')["structured"]


# ---------- SSRF: nothing here may reach the network ----------
@pytest.fixture
def no_network(monkeypatch):
    def boom(*a, **k): raise AssertionError("network was touched")
    monkeypatch.setattr(addjob, "_http_get", boom)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8000/", "http://localhost/admin", "http://10.0.0.5/", "http://192.168.1.1/", "http://172.16.0.9/",
    "http://169.254.169.254/latest/meta-data", "http://[::1]/", "http://0.0.0.0/", "http://2130706433/", "http://0x7f.0.0.1/",
    "http://127.1/", "http://[::ffff:127.0.0.1]/",
])
def test_private_and_loopback_addresses_are_refused(url, no_network):
    with pytest.raises(AddJobError):
        addjob.fetch_page(url)


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://example.com/x", "javascript:alert(1)", "data:text/html,hi", "gopher://example.com", "//example.com",
    "http://user:pass@example.com/", "http://example.com:22/", "http://example.com:8080/", "", "   ", "not a url", "http://" + "a" * 2100,
])
def test_bad_schemes_ports_and_credentials_are_refused(url, no_network):
    with pytest.raises(AddJobError):
        addjob.fetch_page(url)


@pytest.mark.parametrize("url", ["https://www.linkedin.com/jobs/view/123", "https://linkedin.com/jobs/view/1", "https://uk.linkedin.com/jobs/x"])
def test_linkedin_is_never_fetched(url, no_network):
    with pytest.raises(AddJobError, match="LinkedIn"):
        addjob.fetch_page(url)


def _fake(monkeypatch, responses):
    """Route DNS to a public IP and the HTTP layer to canned responses (no real network)."""
    import socket
    real = socket.getaddrinfo
    monkeypatch.setattr(addjob.socket, "getaddrinfo", lambda host, *a, **k:
                        [(2, 1, 6, "", ("93.184.216.34", 0))] if host.endswith("example.com") else real(host, *a, **k))
    seq = iter(responses)
    def get(url):
        r = next(seq)
        resp = requests.Response()
        resp.status_code, resp._content, resp.encoding = r.get("status", 200), r.get("body", "").encode(), "utf-8"
        resp.headers.update({"Content-Type": r.get("ctype", "text/html"), **r.get("headers", {})})
        resp._content_consumed = True          # body is already in memory, as if fully read
        resp.raw = type("Raw", (), {"_connection": None, "close": lambda self: None})()
        return resp
    monkeypatch.setattr(addjob, "_http_get", get)


def test_redirect_to_private_address_is_refused(monkeypatch):
    _fake(monkeypatch, [{"status": 302, "headers": {"Location": "http://127.0.0.1/secret"}}, {"body": "SECRET"}])
    with pytest.raises(AddJobError, match="public website"):                   # blocked by the IP check
        addjob.fetch_page("https://jobs.example.com/x")
    _fake(monkeypatch, [{"status": 302, "headers": {"Location": "http://127.0.0.1:8000/secret"}}, {"body": "SECRET"}])
    with pytest.raises(AddJobError):                                            # your Node service port: blocked by the port rule
        addjob.fetch_page("https://jobs.example.com/x")


def test_redirect_to_linkedin_is_refused(monkeypatch):
    _fake(monkeypatch, [{"status": 301, "headers": {"Location": "https://www.linkedin.com/jobs/view/1"}}])
    with pytest.raises(AddJobError, match="LinkedIn"):
        addjob.fetch_page("https://jobs.example.com/x")


def test_redirect_loop_and_relative_redirect(monkeypatch):
    _fake(monkeypatch, [{"status": 302, "headers": {"Location": "/b"}}] * 10)
    with pytest.raises(AddJobError, match="redirects"):
        addjob.fetch_page("https://jobs.example.com/a")
    _fake(monkeypatch, [{"status": 302, "headers": {"Location": "/b"}}, {"body": "<title>ok</title>"}])
    assert "ok" in addjob.fetch_page("https://jobs.example.com/a")


def test_non_html_error_and_oversize_responses(monkeypatch):
    _fake(monkeypatch, [{"ctype": "application/pdf", "body": "%PDF"}])
    with pytest.raises(AddJobError, match="not a web page"):
        addjob.fetch_page("https://jobs.example.com/a.pdf")
    _fake(monkeypatch, [{"status": 404}])
    with pytest.raises(AddJobError, match="404"):
        addjob.fetch_page("https://jobs.example.com/gone")
    _fake(monkeypatch, [{"body": "x" * (addjob.MAX_BYTES + 10)}])
    with pytest.raises(AddJobError, match="too large"):
        addjob.fetch_page("https://jobs.example.com/huge")


def test_peer_ip_is_rechecked(monkeypatch):
    _fake(monkeypatch, [{"body": "<title>x</title>"}])
    monkeypatch.setattr(addjob, "_peer_ok", lambda resp: False)     # DNS said public, but we connected somewhere private
    with pytest.raises(AddJobError, match="public website"):
        addjob.fetch_page("https://jobs.example.com/x")


def test_uid_is_stable_per_link_and_per_text():
    assert addjob.job_uid("https://x.com/j/1/", "a", "b") == addjob.job_uid("https://X.com/j/1", "z", "y")
    assert addjob.job_uid("", "Dev", "Acme") == addjob.job_uid("", " dev ", "ACME") != addjob.job_uid("", "Dev", "Other")


# ---------- endpoint ----------
PW = {"kab": "correct-horse-1", "wife": "correct-horse-2", "pa": "correct-horse-3"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    from jobagent import users, server, ui
    from jobagent.config import workspace_config
    from jobagent.db import DB
    users.create_user("kab", PW["kab"], "admin"); users.create_user("wife", PW["wife"], "member")
    users.create_user("pa", PW["pa"], "reviewer", owner="kab")
    for n in ("kab", "wife"):
        cfg = workspace_config(users.workspaces_root() / n)
        pathlib.Path(cfg["paths"]["cv_data"]).write_text(json.dumps({"name": n, "experience": []}))
    calls = []
    monkeypatch.setattr(ui.matcher, "score_job", lambda job, cv, llm: calls.append(job["title"]) or
                        {"score": 81, "reasons_for": ["fit"], "gaps": [], "must_have_keywords": ["Java"], "red_flags": []})
    monkeypatch.setattr(ui, "_llm", lambda cfg: None)
    dbs = {n: DB(workspace_config(users.workspaces_root() / n)["paths"]["db"]) for n in ("kab", "wife")}
    return server.app, dbs, calls


def login(app, user):
    c = app.test_client()
    tok = re.search(r'name="?csrf"? value="([0-9a-f]+)"', c.get("/login").text).group(1)
    assert c.post("/login", data={"csrf": tok, "username": user, "password": PW[user]}).status_code == 302
    return c


def add(c, **body):
    return c.post("/jobs/add", headers=H, json=body)


PASTED = dict(title="Head of Engineering", company="MCOPA", location="Lagos",
              description="Lead the payments platform team. Requirements: 8+ years backend, Java, PostgreSQL.",
              url="https://www.linkedin.com/jobs/view/4300000000")


def test_pasted_linkedin_job_is_added_scored_and_queued(env):
    app, dbs, calls = env
    c = login(app, "kab")
    r = add(c, **PASTED)
    assert r.status_code == 200 and "warning" not in r.get_json()
    job = dbs["kab"].job(r.get_json()["id"])
    assert job["status"] == "queued" and job["score"] == 81 and job["source"] == "manual" and job["url"] == PASTED["url"]
    assert calls == ["Head of Engineering"]
    assert "Head of Engineering" in c.get("/").text and c.get(f"/job/{job['id']}").status_code == 200
    assert dbs["wife"].jobs() == []                                           # nobody else gets it


def test_linkedin_link_alone_is_not_fetched_and_explains_why(env, no_network):
    app, dbs, _ = env
    r = add(login(app, "kab"), url="https://www.linkedin.com/jobs/view/1")
    assert r.status_code == 400 and "LinkedIn" in r.get_json()["error"] and dbs["kab"].jobs() == []


def test_adding_same_job_twice_does_not_duplicate_or_rescore(env):
    app, dbs, calls = env
    c = login(app, "kab")
    a, b = add(c, **PASTED).get_json(), add(c, **PASTED).get_json()
    assert a["id"] == b["id"] and b["existing"] and len(dbs["kab"].jobs()) == 1 and len(calls) == 1


def test_an_already_filtered_job_is_brought_back(env):
    app, dbs, _ = env
    jid, _ = dbs["kab"].upsert_job({"uid": "remotive:9", "source": "remotive", "title": "Dev", "company": "X", "url": "https://x.com/j/9"})
    dbs["kab"].set_job(jid, status="rejected_filter")
    r = add(login(app, "kab"), url="https://x.com/j/9", title="Dev", company="X", description="d" * 60)
    assert r.get_json() == {"ok": True, "id": jid, "existing": True} and dbs["kab"].job(jid)["status"] == "queued"


def test_url_only_reads_the_page(env, monkeypatch):
    from jobagent import ui
    app, dbs, _ = env
    monkeypatch.setattr(ui.addjob, "fetch_page", lambda url: JOB_PAGE)
    r = add(login(app, "wife"), url="https://careers.example.com/head-of-eng")
    j = dbs["wife"].job(r.get_json()["id"])
    assert (j["title"], j["company"], j["location"], j["salary"]) == ("Head of Engineering", "MCOPA", "Lagos, NG", "USD 4000-6000")
    # what the user types wins over what the page says
    r2 = add(login(app, "wife"), url="https://careers.example.com/other", title="My title")
    assert dbs["wife"].job(r2.get_json()["id"])["title"] == "My title"


def test_validation_errors(env):
    app, dbs, _ = env
    c = login(app, "kab")
    assert add(c, title="x", company="y").status_code == 400                                  # no description
    assert "company" in add(c, title="x", description="d" * 60).get_json()["error"]
    for bad in ("javascript:alert(1)", "file:///etc/passwd", "ftp://x.com/a", "http://127.0.0.1:8000/", "http://localhost/"):
        assert add(c, url=bad).status_code == 400, bad
        assert add(c, **{**PASTED, "url": bad}).status_code == 400 or bad.startswith("http://127") or bad.startswith("http://localhost"), bad
    assert dbs["kab"].jobs() == [] or all(j["url"].startswith("http") for j in dbs["kab"].jobs())


def test_javascript_url_never_becomes_a_clickable_link(env):
    from jobagent import users
    app, dbs, _ = env
    jid, _ = dbs["kab"].upsert_job({"uid": "evil:1", "source": "x", "title": "Dev", "company": "X", "url": "javascript:alert(1)"})
    page = login(app, "kab").get(f"/job/{jid}").text
    assert "javascript:alert" not in page and "No link saved" in page


def test_scoring_failure_still_adds_the_job_with_a_warning(env, monkeypatch):
    from jobagent import ui
    app, dbs, _ = env
    def boom(*a): raise RuntimeError("Daily AI call limit (400) reached")
    monkeypatch.setattr(ui.matcher, "score_job", boom)
    r = add(login(app, "kab"), **PASTED).get_json()
    assert "limit" in r["warning"] and dbs["kab"].job(r["id"])["status"] == "queued" and dbs["kab"].job(r["id"])["score"] is None


def test_needs_cv_login_role_and_csrf(env):
    from jobagent import users
    app, dbs, _ = env
    (users.workspaces_root() / "wife" / "cv_data.json").unlink()
    assert "CV" in add(login(app, "wife"), **PASTED).get_json()["error"]
    anon = app.test_client()
    assert anon.get("/jobs/add").status_code == 302 and anon.post("/jobs/add", headers=H, json=PASTED).status_code == 401
    pa = login(app, "pa")
    assert pa.get("/jobs/add").status_code == 403 and add(pa, **PASTED).status_code == 403          # reviewers cannot add jobs
    kab = login(app, "kab")
    assert kab.post("/jobs/add", json=PASTED).status_code == 403                                      # no X-Requested-With
    assert kab.get("/jobs/add").status_code == 200 and "Add a job" in kab.get("/").text


def test_long_fields_are_clipped_and_output_is_escaped(env):
    app, dbs, _ = env
    c = login(app, "kab")
    r = add(c, title="<script>alert(1)</script>" + "t" * 500, company="C", description="d" * 30000).get_json()
    j = dbs["kab"].job(r["id"])
    assert len(j["title"]) == 200 and len(j["description"]) == 20000
    page = c.get("/").text + c.get(f"/job/{r['id']}").text
    assert "<script>alert(1)</script>" not in page
