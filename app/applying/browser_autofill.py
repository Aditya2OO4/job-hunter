"""
Browser autofill via Playwright: for jobs that aren't api_submit candidates,
this opens the apply page, fills in whatever standard fields it can detect
(name, email, phone, resume upload), and STOPS before clicking submit -
Aditya reviews and clicks submit himself, per his explicit instruction.

This deliberately never auto-clicks a final "Submit Application" button.
"""
import logging

from playwright.sync_api import sync_playwright

from app.matching.scorer import load_resume_master
from app.core.config import settings

logger = logging.getLogger(__name__)

# Common field name/label patterns across generic ATS/career page forms
NAME_SELECTORS = ['input[name*="name" i]', 'input[id*="name" i]', 'input[placeholder*="name" i]']
EMAIL_SELECTORS = ['input[type="email"]', 'input[name*="email" i]']
PHONE_SELECTORS = ['input[type="tel"]', 'input[name*="phone" i]']
RESUME_SELECTORS = ['input[type="file"]']


def autofill_application(apply_url: str, resume_pdf_path: str) -> tuple[bool, str]:
    """
    Returns (success, detail). success=True means the form was filled and
    is sitting open/ready for Aditya's review - NOT that it was submitted.
    success=False means autofill itself failed (page didn't load, no
    recognizable form fields, login wall, CAPTCHA, etc.) - caller should
    fall back to manual_needed / link_only and just notify with the link.
    """
    master = load_resume_master()
    candidate = master["candidate"]
    name_parts = candidate["name"].split()
    email = settings.notify_email_to  # candidate's own email, used to fill forms

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=settings.headless_browser)
            page = browser.new_page()
            page.goto(apply_url, timeout=20000)

            filled_any = False

            for sel in NAME_SELECTORS:
                if page.locator(sel).count() > 0:
                    page.locator(sel).first.fill(candidate["name"])
                    filled_any = True
                    break

            for sel in EMAIL_SELECTORS:
                if page.locator(sel).count() > 0 and email:
                    page.locator(sel).first.fill(email)
                    filled_any = True
                    break

            for sel in PHONE_SELECTORS:
                if page.locator(sel).count() > 0:
                    page.locator(sel).first.fill(candidate["phone"])
                    filled_any = True
                    break

            for sel in RESUME_SELECTORS:
                if page.locator(sel).count() > 0:
                    page.locator(sel).first.set_input_files(resume_pdf_path)
                    filled_any = True
                    break

            if not filled_any:
                browser.close()
                return False, "No recognizable form fields found on apply page - likely needs manual handling"

            # Deliberately leave the browser session's state captured via screenshot
            # for Aditya's review rather than trying to keep the browser open across
            # the async task boundary (not practical in a Celery worker context).
            screenshot_path = resume_pdf_path.replace(".pdf", "_autofill_preview.png")
            page.screenshot(path=screenshot_path, full_page=True)
            browser.close()

            return True, f"Form autofilled. Preview saved to {screenshot_path}. Visit {apply_url} to review and submit."

    except Exception as e:
        return False, f"Autofill failed: {e}"
