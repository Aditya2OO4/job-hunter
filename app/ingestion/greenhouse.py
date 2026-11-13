"""
Greenhouse ingestion.

Greenhouse exposes a public, unauthenticated job board API per company:
  https://boards-api.greenhouse.io/v1/boards/{company_slug}/jobs?content=true

There's no global "search all Greenhouse jobs" endpoint - you ingest per company, so
this is fed by the board list in company_boards.py (and, via url_resolver, by any
Greenhouse link an aggregator returns).

The list endpoint is cheap without `content` (title, location, dates) and heavy with
it (every job's full HTML), so board ingestion lists first, filters, and only then
fetches the descriptions of the few jobs worth reading (fetch_job_detail).

Greenhouse also supports application submission via:
  POST https://boards-api.greenhouse.io/v1/boards/{company_slug}/jobs/{job_id}
(multipart form matching the job's `questions` schema) - used by the `applying`
layer for ApplyType.api_submit when ENABLE_API_SUBMIT is on.
"""
import logging
from typing import Iterable

import httpx

from app.ingestion.common import company_name, parse_dt
from app.models.job import ApplyType, SourcePlatform

logger = logging.getLogger(__name__)

GREENHOUSE_BASE = "https://boards-api.greenhouse.io/v1/boards"


def fetch_company_jobs(company_slug: str, content: bool = True) -> list[dict]:
    """All open jobs on a company's board. content=False skips the (large) job descriptions."""
    url = f"{GREENHOUSE_BASE}/{company_slug}/jobs"
    resp = httpx.get(url, params={"content": "true" if content else "false"}, timeout=30)
    if resp.status_code != 200:
        logger.warning(f"Greenhouse board '{company_slug}' returned HTTP {resp.status_code}")
        return []
    return resp.json().get("jobs", [])


def fetch_job_detail(company_slug: str, job_id: str | int) -> dict | None:
    """One job including its HTML description."""
    resp = httpx.get(f"{GREENHOUSE_BASE}/{company_slug}/jobs/{job_id}", timeout=30)
    if resp.status_code != 200:
        logger.warning(f"Greenhouse job {company_slug}/{job_id} returned HTTP {resp.status_code}")
        return None
    return resp.json()


def normalize_job(company_slug: str, raw: dict) -> dict:
    """Convert a raw Greenhouse job dict into our common JobPosting schema."""
    location = (raw.get("location") or {}).get("name", "")
    return {
        "source": SourcePlatform.greenhouse,
        "source_job_id": str(raw["id"]),
        "apply_url": raw.get("absolute_url", ""),
        "apply_type": ApplyType.api_submit,  # Greenhouse supports programmatic submission
        "title": raw.get("title", ""),
        "company": raw.get("company_name") or company_name(company_slug),
        "location": location,
        "remote": "remote" in location.lower(),
        "jd_raw_text": raw.get("content", ""),  # HTML - converted to text in the matching stage
        # first_published is when it went live; updated_at moves on every edit.
        "posted_at": parse_dt(raw.get("first_published") or raw.get("updated_at")),
    }


def fetch_jobs_for_companies(company_slugs: Iterable[str]) -> list[dict]:
    """Pull + normalize jobs (with descriptions) across a list of Greenhouse company slugs."""
    results = []
    for slug in company_slugs:
        raw_jobs = fetch_company_jobs(slug)
        results.extend(normalize_job(slug, j) for j in raw_jobs)
    return results
