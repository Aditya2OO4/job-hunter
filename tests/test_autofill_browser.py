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
    assert v["email"] == "me@example.com" and v["phone"].startswith("+91")
    assert "resume" in filled and "email" in filled
    assert page.evaluate("document.querySelector('input[type=file]').files.length") == 1
    # linkedin in resume_master.json is a placeholder, so it must not be typed in
    assert v["urls[LinkedIn]"] == ""


def test_single_full_name_field(page, tmp_path):
    page.set_content(FULL_NAME_FORM)
    fill_form(page, get_candidate(), str(tmp_path / "none.pdf"))
    v = _values(page)
    assert v["name"] == "Aditya Sunil Nalla" and v["company_name"] == ""
