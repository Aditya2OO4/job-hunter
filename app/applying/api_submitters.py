"""
API-based application submission for ATS platforms that support it.

Greenhouse and Lever both expose endpoints that accept actual application
submissions (resume file + basic candidate info), not just job browsing.
This is the ApplyType.api_submit path - the only fully automatic path with
no human click required.
"""
import logging
import os

import httpx

from app.applying.candidate import get_candidate

logger = logging.getLogger(__name__)


# NOTE: both endpoints need the employer's API key to accept a POST, so they
# normally return 401/403. They are only attempted when settings.enable_api_submit
# is on (see applying/orchestrator.py); the default path is browser autofill.


def submit_greenhouse(company_slug: str, job_id: str, resume_pdf_path: str) -> tuple[bool, str]:
    """
    Greenhouse application submission via their public apply endpoint.
    NOTE: Exact field requirements (resume, name, email, phone, custom questions)
    vary per job board - this submits the baseline required fields. Boards with
    extra mandatory custom questions will fail and should fall back to
    autofill_review automatically (caller handles this).
    """
    candidate = get_candidate()

    url = f"https://boards-api.greenhouse.io/v1/boards/{company_slug}/jobs/{job_id}"

    try:
        with open(resume_pdf_path, "rb") as f:
            files = {"resume": (os.path.basename(resume_pdf_path), f, "application/pdf")}
            data = {
                "first_name": candidate.first_name,
                "last_name": candidate.last_name,
                "email": candidate.email,
                "phone": candidate.phone,
            }
            resp = httpx.post(url, data=data, files=files, timeout=20)

        if resp.status_code in (200, 201):
            return True, "Submitted successfully via Greenhouse API"
        return False, f"Greenhouse rejected submission (status {resp.status_code}): {resp.text[:300]}"
    except Exception as e:
        return False, f"Greenhouse submission error: {e}"


def submit_lever(company_slug: str, posting_id: str, resume_pdf_path: str) -> tuple[bool, str]:
    """
    Lever application submission via their postings apply endpoint.
    Same caveat as Greenhouse - custom required questions per-board can cause
    rejection; caller falls back to autofill_review on failure.
    """
    candidate = get_candidate()

    url = f"https://api.lever.co/v0/postings/{company_slug}/{posting_id}/apply"

    try:
        with open(resume_pdf_path, "rb") as f:
            files = {"resume": (os.path.basename(resume_pdf_path), f, "application/pdf")}
            data = {
                "name": candidate.full_name,
                "email": candidate.email,
                "phone": candidate.phone,
            }
            resp = httpx.post(url, data=data, files=files, timeout=20)

        if resp.status_code in (200, 201):
            return True, "Submitted successfully via Lever API"
        return False, f"Lever rejected submission (status {resp.status_code}): {resp.text[:300]}"
    except Exception as e:
        return False, f"Lever submission error: {e}"
