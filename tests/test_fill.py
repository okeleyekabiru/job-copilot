import sys, pathlib, json
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import pytest
pw = pytest.importorskip("playwright.sync_api")
from jobagent import apply as ap

HTML = """<form>
<label for=fn>Full name</label><input id=fn name=name required>
<label for=em>Email</label><input id=em type=email required>
<label for=cv>Resume</label><input id=cv type=file required>
<label for=sp>Will you require sponsorship?</label>
<select id=sp><option>Yes</option><option>No</option></select>
<fieldset><legend>Willing to relocate?</legend>
<label><input type=radio name=rel value=y> Yes</label><label><input type=radio name=rel value=n> No</label></fieldset>
<label for=why>Why do you want this job?</label><textarea id=why required></textarea>
<label for=x>Mystery field</label><input id=x required>
</form>"""

class FakeLLM:
    def json(self, system, prompt, **k):
        fields = json.loads(prompt.split("FORM FIELDS:\n")[1])
        ans = []
        for f in fields:
            l = f["label"].lower()
            v, c = None, 0.9
            if "full name" in l: v = "Kabiru Test"
            elif "email" in l: v = "k@example.com"
            elif "sponsorship" in l: v = "No"
            elif "relocate" in l: v = "No (remote only)"
            elif "why" in l: v = "Because of fit."
            ans.append({"id": f["id"], "value": v, "confidence": c if v else 0})
        return {"answers": ans}

def test_fill(tmp_path):
    cvf = tmp_path / "cv.pdf"; cvf.write_bytes(b"%PDF-1.4 test")
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"no chromium: {e}")
        page = b.new_page(); page.set_content(HTML)
        rep = ap.fill_form({"candidate": {}}, FakeLLM(), page, {"cv_path": str(cvf), "cover_path": ""}, {"title": "T", "company": "C", "description": ""}, {})
        assert page.input_value("#fn") == "Kabiru Test"
        assert page.input_value("#sp") == "No"
        assert page.is_checked("input[value=n]")
        assert page.input_value("#why") == "Because of fit."
        assert any("Mystery" in l for l, _ in rep["left_blank"])
        assert rep["uploaded"]
        b.close()


LONG = """<form onsubmit="window.__submitted=true;return false">
<label for=a>Name</label><input id=a name=name>
<div style="height:3000px">long section</div>
<button type=button id=nav>Back</button><button type=submit id=go>Submit Application</button></form>"""


def _in_view(page, sel):
    return page.evaluate("""s => { const r = document.querySelector(s).getBoundingClientRect();
        return r.top >= 0 && r.bottom <= window.innerHeight }""", sel)


def test_reveal_submit_scrolls_to_the_button_outlines_it_and_never_clicks_it():
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"no chromium: {e}")
        page = b.new_page(viewport={"width": 900, "height": 600}); page.set_content(LONG)
        assert not _in_view(page, "#go")                                   # starts far below the fold, as on a real long form
        assert ap.reveal_submit(page) is True
        assert _in_view(page, "#go")
        assert "rgb(249, 115, 22)" in page.evaluate("getComputedStyle(document.querySelector('#go')).outlineColor")
        assert page.evaluate("window.__submitted") is None                 # the form was NOT submitted
        b.close()


def test_reveal_submit_finds_a_button_by_name_and_inside_an_iframe():
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"no chromium: {e}")
        page = b.new_page(viewport={"width": 900, "height": 600})
        page.set_content("<div style='height:2000px'>x</div><button id=a>Apply now</button>")      # no type=submit: found by name
        assert ap.reveal_submit(page) is True and _in_view(page, "#a")
        inner = LONG.replace('"', "&quot;")
        page.set_content(f'<p>host</p><iframe style="width:800px;height:500px" srcdoc="{inner}"></iframe>')
        page.wait_for_timeout(300)
        assert ap.reveal_submit(page) is True                                 # the form lives in a frame
        assert page.frames[1].evaluate("document.querySelector('#go').style.outline") != ""
        b.close()


def test_reveal_submit_reports_when_there_is_no_submit_button():
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"no chromium: {e}")
        page = b.new_page(); page.set_content("<input><button type=button>Cancel</button>")
        assert ap.reveal_submit(page) is False
        b.close()
