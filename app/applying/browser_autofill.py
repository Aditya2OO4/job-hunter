"""
Browser autofill via Playwright: for jobs that aren't api_submit candidates,
this opens the apply page, fills in whatever standard fields it can detect
(name, email, phone, resume upload), and STOPS before clicking submit.

This deliberately never auto-clicks a final "Submit Application" button.

Limitation worth knowing: a Celery worker can't hand a live browser to a human,
so the browser is closed after filling. What Aditya actually gets is a
screenshot proving which fields were filled, plus the link and the tailored
PDF (attached to the notification email) - he re-enters the few fields on the
real page. The notification says this plainly instead of promising a
ready-to-submit form.
"""
import logging
import os

from playwright.sync_api import sync_playwright

from app.applying.candidate import get_candidate
from app.core.config import settings

logger = logging.getLogger(__name__)

# Exact-name selectors first so a loose 'name*="name"' can't grab fields like
# "company_name" / "username" / "filename" before the real one.
FIRST_NAME_SELECTORS = [
    'input[name="first_name" i]', 'input[name="firstName" i]', 'input[id="first_name" i]',
    'input[id="firstName" i]', 'input[autocomplete="given-name"]', 'input[placeholder*="first name" i]',
]
LAST_NAME_SELECTORS = [
    'input[name="last_name" i]', 'input[name="lastName" i]', 'input[id="last_name" i]',
    'input[id="lastName" i]', 'input[autocomplete="family-name"]', 'input[placeholder*="last name" i]',
]
FULL_NAME_SELECTORS = [
    'input[name="name" i]', 'input[id="name" i]', 'input[name="full_name" i]', 'input[name="fullName" i]',
    'input[autocomplete="name"]', 'input[placeholder*="full name" i]', 'input[placeholder="name" i]',
]
EMAIL_SELECTORS = ['input[type="email"]', 'input[name="email" i]', 'input[id="email" i]', 'input[autocomplete="email"]']
PHONE_SELECTORS = ['input[type="tel"]', 'input[name="phone" i]', 'input[id="phone" i]', 'input[autocomplete="tel"]']
LINKEDIN_SELECTORS = ['input[name*="linkedin" i]', 'input[id*="linkedin" i]', 'input[placeholder*="linkedin" i]']
RESUME_SELECTORS = ['input[type="file"]']


def _fill_first(page, selectors: list[str], value: str, label: str, filled: list[str]) -> bool:
    if not value:
        return False
    for sel in selectors:
        loc = page.locator(sel)
        if loc.count() > 0:
            try:
                loc.first.fill(value, timeout=3000)
                filled.append(label)
                return True
            except Exception as e:
                logger.debug(f"Could not fill {label} via {sel}: {e}")
    return False


def fill_form(page, candidate, resume_pdf_path: str) -> list[str]:
    """Fill whatever standard fields exist on the loaded page; returns labels of what was filled."""
    filled: list[str] = []

    # Prefer split first/last fields; use a single full-name field only
    # if there are no split ones (never put the full name in first_name).
    got_first = _fill_first(page, FIRST_NAME_SELECTORS, candidate.first_name, "first name", filled)
    got_last = _fill_first(page, LAST_NAME_SELECTORS, candidate.last_name, "last name", filled)
    if not (got_first or got_last):
        _fill_first(page, FULL_NAME_SELECTORS, candidate.full_name, "name", filled)

    _fill_first(page, EMAIL_SELECTORS, candidate.email, "email", filled)
    _fill_first(page, PHONE_SELECTORS, candidate.phone, "phone", filled)
    if candidate.linkedin:
        _fill_first(page, LINKEDIN_SELECTORS, candidate.linkedin, "linkedin", filled)

    for sel in RESUME_SELECTORS:
        if page.locator(sel).count() > 0:
            try:
                page.locator(sel).first.set_input_files(resume_pdf_path, timeout=5000)
                filled.append("resume")
                break
            except Exception as e:
                logger.debug(f"Resume upload via {sel} failed: {e}")
    return filled


def autofill_application(apply_url: str, resume_pdf_path: str) -> tuple[bool, str]:
    """
    Returns (success, detail). success=True means at least one field was filled
    and a screenshot saved - NOT that anything was submitted. success=False
    means autofill itself failed (page didn't load, no recognizable form
    fields, login wall, CAPTCHA, etc.); the caller falls back to manual_needed
    and notifies with the link.
    """
    candidate = get_candidate()
    screenshot_path = os.path.splitext(resume_pdf_path)[0] + "_autofill_preview.png"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=settings.headless_browser)
            try:
                page = browser.new_page()
                page.goto(apply_url, timeout=20000)
                filled = fill_form(page, candidate, resume_pdf_path)

                if not filled:
                    return False, "No recognizable form fields found on apply page - likely needs manual handling"

                page.screenshot(path=screenshot_path, full_page=True)
            finally:
                browser.close()

        return True, (
            f"Autofill filled: {', '.join(filled)}. Preview screenshot: {screenshot_path}. "
            f"The browser session is not kept open - apply at {apply_url} using the attached resume."
        )

    except Exception as e:
        return False, f"Autofill failed: {e}"
