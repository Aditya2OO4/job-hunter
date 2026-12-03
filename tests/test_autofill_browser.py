"""Exercises the autofill selectors against a real headless Chromium (skipped if unavailable)."""
import pytest

from app.applying.browser_autofill import fill_form
from app.applying.candidate import get_candidate

sync_api = pytest.importorskip("playwright.sync_api")

SPLIT_FORM = """
<form>
  <input name="company_name" placeholder="Company name">
  <input name="username">
  <input id="first_name" name="first_name">
  <input id="last_name" name="last_name">
  <input type="email" name="email">
  <input type="tel" name="phone">
  <input name="urls[LinkedIn]" placeholder="LinkedIn URL">
  <input type="file" name="resume">
</form>"""

FULL_NAME_FORM = '<form><input name="company_name"><input name="name"><input type="email"></form>'


@pytest.fixture
def page(tmp_path):
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:  # browser binary not installed
            pytest.skip(f"chromium unavailable: {e}")
        yield browser.new_page()
        browser.close()


def _values(page):
    return page.evaluate("Object.fromEntries([...document.querySelectorAll('input')].map(i => [i.name || i.id, i.value]))")


def test_split_name_fields_filled_and_unrelated_fields_untouched(page, tmp_path):
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    page.set_content(SPLIT_FORM)
    filled = fill_form(page, get_candidate(), str(pdf))
    v = _values(page)
    assert v["first_name"] == "Aditya" and v["last_name"] == "Sunil Nalla"
    assert v["company_name"] == "" and v["username"] == ""   # old 'name*=name' selector hit these
    assert v["email"] == "naditya1412@gmail.com" and v["phone"].startswith("+91")
    assert "resume" in filled and "email" in filled
    assert page.evaluate("document.querySelector('input[type=file]').files.length") == 1
    assert v["urls[LinkedIn]"] == "https://www.linkedin.com/in/aditya-nalla-393709256/"


def test_single_full_name_field(page, tmp_path):
    page.set_content(FULL_NAME_FORM)
    fill_form(page, get_candidate(), str(tmp_path / "none.pdf"))
    v = _values(page)
    assert v["name"] == "Aditya Sunil Nalla" and v["company_name"] == ""


# --- auto-submit ---------------------------------------------------------------

from app.applying.browser_autofill import submit_on_page

SUBMITTABLE = """
<form onsubmit="event.preventDefault(); document.body.innerHTML = '<h1>Thank you for applying.</h1>'">
  <input id="first_name" name="first_name" required><input id="last_name" name="last_name" required>
  <input type="email" name="email" required><input type="tel" name="phone">
  <input type="file" name="resume" required>
  <button type="submit">Submit application</button>
</form>"""


def _pdf(tmp_path):
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    return str(pdf)


def test_submits_and_reports_confirmation(page, tmp_path):
    page.set_content(SUBMITTABLE)
    outcome, detail = submit_on_page(page, get_candidate(), _pdf(tmp_path))
    assert outcome == "submitted", detail


def test_does_not_submit_with_unanswerable_required_question(page, tmp_path):
    page.set_content(SUBMITTABLE.replace("<button", '<textarea name="why" required></textarea><button'))
    outcome, detail = submit_on_page(page, get_candidate(), _pdf(tmp_path))
    assert outcome == "not_submitted" and "why" in detail
    assert "Thank you" not in page.inner_text("body")  # the form was never sent


def test_does_not_submit_behind_a_captcha(page, tmp_path):
    page.set_content(SUBMITTABLE.replace("<button", '<div class="g-recaptcha"></div><button'))
    outcome, detail = submit_on_page(page, get_candidate(), _pdf(tmp_path))
    assert outcome == "not_submitted" and "CAPTCHA" in detail


def test_click_without_confirmation_is_reported_as_unconfirmed(page, tmp_path):
    page.set_content(SUBMITTABLE.replace("document.body.innerHTML = '<h1>Thank you for applying.</h1>'", "void 0"))
    outcome, _ = submit_on_page(page, get_candidate(), _pdf(tmp_path))
    assert outcome == "unconfirmed"
