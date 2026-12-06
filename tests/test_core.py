import json, sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import yaml, pytest
from jobagent import eligibility, search, cv as cvmod, mailwatch
from jobagent.db import DB

CFG = yaml.safe_load(open(pathlib.Path(__file__).resolve().parent.parent / "config.example.yaml"))

def J(loc="", desc="", title="Senior Backend Engineer"):
    return {"title": title, "company": "Acme", "location": loc, "description": desc}

@pytest.mark.parametrize("loc,desc,expect", [
    ("Worldwide", "", True),
    ("Anywhere", "Build APIs", True),
    ("Africa", "", True),
    ("USA Only", "", False),
    ("Remote - US", "Must reside in the US and be authorized to work in the US", False),
    ("Remote", "We are a fully remote team. Hybrid roles in NYC.", None),
    ("Remote", "You must be a US citizen with security clearance", False),
    ("Europe", "Open to EMEA candidates", False),
    ("Remote", "Hiring across Africa and Europe", True),
    ("London (Hybrid)", "come to office 3 days", False),
])
def test_eligibility(loc, desc, expect):
    ok, why = eligibility.rule_check(J(loc, desc), CFG)
    assert ok is expect, why

def test_title_filter():
    assert search.title_ok(J(title="Senior Java Developer"), CFG)
    assert not search.title_ok(J(title="Backend Engineering Intern"), CFG)
    assert not search.title_ok(J(title="Account Executive", desc="sales"), CFG)

MASTER = {"name": "K", "experience": [
    {"company": "FNZ", "title": "Software Engineer", "start": "2019-01", "end": "2021-06",
     "bullets": ["Cut batch time by 40%", "Built Java services"]}],
    "skills": [{"group": "Lang", "items": ["Java", "C#"]}], "education": [], "certifications": []}

def test_validate_ok_and_reject():
    good = json.loads(json.dumps(MASTER)); good["experience"][0]["bullets"] = ["Reduced batch runtime 40%"]
    assert cvmod.validate_tailored(MASTER, good) == []
    bad = json.loads(json.dumps(MASTER))
    bad["experience"][0]["bullets"] = ["Cut batch time by 95%"]
    bad["experience"][0]["title"] = "Staff Engineer"
    bad["skills"][0]["items"].append("Kubernetes")
    p = cvmod.validate_tailored(MASTER, bad)
    assert any("95" in x for x in p) and any("title" in x for x in p) and any("Kubernetes" in x for x in p)
    fake = json.loads(json.dumps(MASTER)); fake["experience"].append(
        {"company": "Google", "title": "SWE", "start": "2022-01", "end": "Present", "bullets": []})
    assert any("unknown" in x for x in cvmod.validate_tailored(MASTER, fake))

def test_render_docx(tmp_path):
    out = cvmod.render_docx({**MASTER, "headline": "Backend", "summary": "x", "contact": {"email": "a@b.c"}}, str(tmp_path / "cv.docx"))
    assert "Cut batch time by 40%" in cvmod.docx_text(out)

def test_db_dedupe(tmp_path):
    db = DB(str(tmp_path / "t.db"))
    j = {"uid": "x:1", "source": "x", "title": "T", "company": "C", "url": "http://u"}
    assert db.upsert_job(j)[1] is True and db.upsert_job(j)[1] is False

def test_mail_match():
    apps = [{"id": 1, "company": "Acme Inc"}, {"id": 2, "company": "Globex"}]
    m = {"sender": "no-reply@us.greenhouse-mail.io", "subject": "Thanks for applying to Globex", "body": ""}
    assert mailwatch.match_application(m, apps) == 2
    assert mailwatch.match_application({"sender": "x", "subject": "hi", "body": "nothing"}, apps) is None

def test_country_lock_and_keyword_boundary():
    assert eligibility.rule_check(J("Poland", "We hire worldwide"), CFG)[0] is False
    assert eligibility.rule_check(J("Germany, Ireland, UK", "worldwide"), CFG)[0] is False
    assert eligibility.rule_check(J("Africa, Europe", ""), CFG)[0] is True
    assert eligibility.rule_check(J("Remote", ""), CFG)[0] is None
    assert not search.title_ok(J(title="Public Sector Partnerships", desc="sector"), CFG)
    assert not search.title_ok(J(title="Inside Sales Contractor"), CFG)
    assert search.title_ok(J(title="Technical Lead, Payments"), CFG)
