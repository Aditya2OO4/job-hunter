"""
Browser autofill via Playwright: for jobs that aren't api_submit candidates,
this opens the apply page, fills in whatever standard fields it can detect
(name, email, phone, resume upload), and STOPS before clicking submit.

autofill_application never clicks a final "Submit Application" button. The opt-in
submit_application (settings.auto_submit) does, but only on a form it could complete
on its own, and it only reports success after the page confirms the application.

Limitation worth knowing: a Celery worker can't hand a live browser to a human,
so the browser is closed after filling. What Aditya actually gets is a
screenshot proving which fields were filled, plus the link and the tailored
PDF (attached to the notification email) - he re-enters the few fields on the
real page. The notification says this plainly instead of promising a
ready-to-submit form.
"""
import json
import logging
import os
import re

from playwright.sync_api import sync_playwright

from app.applying.candidate import get_candidate
from app.core.config import settings
from app.ingestion.url_resolver import is_aggregator_url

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
                if is_aggregator_url(page.url):
                    # e.g. Adzuna's landing page: its only field is Adzuna's own email box.
                    return False, f"Apply link stays on a job aggregator ({page.url}) - open the employer's posting and apply there"
                filled = fill_form(page, candidate, resume_pdf_path)

                if not filled:
                    return False, "No recognizable form fields found on apply page - likely needs manual handling"
                if filled == ["email"]:
                    return False, "Only an email box was found (likely a job-alert signup, not an application form)"

                page.screenshot(path=screenshot_path, full_page=True)
            finally:
                browser.close()

        return True, (
            f"Autofill filled: {', '.join(filled)}. Preview screenshot: {screenshot_path}. "
            f"The browser session is not kept open - apply at {apply_url} using the attached resume."
        )

    except Exception as e:
        return False, f"Autofill failed: {e}"


# --- Opt-in auto-submit -------------------------------------------------------

SUBMIT_SELECTORS = [
    'button:has-text("submit application")',  # :has-text is a case-insensitive substring match
    'input[type="submit"]', 'button[type="submit"]', 'button:has-text("submit")',
]
CAPTCHA_SELECTORS = [
    'iframe[src*="recaptcha"]', 'iframe[src*="hcaptcha"]', '.g-recaptcha', '.h-captcha',
    '[data-sitekey]', 'iframe[src*="turnstile"]',
]
CONFIRMATION_RE = (
    r"thank you for (applying|your application|submitting)|application (has been |was )?(submitted|received)"
    r"|received your application|successfully submitted"
)
CONFIRMATION_URL_PARTS = ("/thanks", "/confirmation", "/submitted", "application_submitted", "/success")

_EMPTY_REQUIRED_JS = """() => [...document.querySelectorAll(
  'input[required], select[required], textarea[required], [aria-required="true"]')]
  .filter(e => e.offsetParent !== null && e.type !== 'hidden')
  .filter(e => (e.type === 'checkbox' || e.type === 'radio') ? !e.checked
                : e.type === 'file' ? !(e.files && e.files.length) : !String(e.value || '').trim())
  .map(e => e.getAttribute('aria-label') || e.name || e.id || e.placeholder || e.tagName.toLowerCase())"""


def _confirmed(page) -> bool:
    if any(part in page.url.lower() for part in CONFIRMATION_URL_PARTS):
        return True
    try:
        return bool(re.search(CONFIRMATION_RE, page.inner_text("body", timeout=3000), re.I))
    except Exception:
        return False


def submit_on_page(page, candidate, resume_pdf_path: str) -> tuple[str, str]:
    """
    Fill the loaded page and submit it if (and only if) nothing is left that we cannot answer.
    Returns (outcome, detail): "submitted" (the page confirmed it), "unconfirmed" (we clicked
    submit but saw no confirmation - the application may have gone through), or "not_submitted"
    (nothing was sent: no form, a CAPTCHA, or required questions we have no answer for).
    """
    filled = fill_form(page, candidate, resume_pdf_path)
    if not filled:
        return "not_submitted", "No recognizable form fields found on apply page"
    if any(page.locator(sel).count() > 0 for sel in CAPTCHA_SELECTORS):
        return "not_submitted", f"A CAPTCHA protects this form (filled: {', '.join(filled)}) - needs a human"
    missing = page.evaluate(_EMPTY_REQUIRED_JS)
    if missing:
        return "not_submitted", f"Required fields with no known answer: {', '.join(missing[:6])}"

    button = next((page.locator(s).first for s in SUBMIT_SELECTORS if page.locator(s).count() > 0), None)
    if button is None:
        return "not_submitted", "No submit button found"
    button.click(timeout=5000)
    try:
        page.wait_for_function(
            f"() => new RegExp({json.dumps(CONFIRMATION_RE)}, 'i').test(document.body.innerText) "
            f"|| {json.dumps(list(CONFIRMATION_URL_PARTS))}.some(p => location.href.toLowerCase().includes(p))",
            timeout=15000,
        )
    except Exception:
        pass
    if _confirmed(page):
        return "submitted", f"Submitted through the browser (filled: {', '.join(filled)}); the page confirmed it."
    return "unconfirmed", (
        f"Clicked submit (filled: {', '.join(filled)}) but the page showed no confirmation - "
        "check your inbox for a confirmation before applying again."
    )


def submit_application(apply_url: str, resume_pdf_path: str) -> tuple[str, str]:
    """Open apply_url in a browser and try submit_on_page. Never raises."""
    candidate = get_candidate()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=settings.headless_browser)
            try:
                page = browser.new_page()
                page.goto(apply_url, timeout=20000)
                return submit_on_page(page, candidate, resume_pdf_path)
            finally:
                browser.close()
    except Exception as e:
        return "not_submitted", f"Auto-submit failed: {e}"
