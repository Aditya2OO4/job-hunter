"""
Greenhouse ingestion.

Greenhouse exposes a public, unauthenticated job board API per company:
  https://boards-api.greenhouse.io/v1/boards/{company_slug}/jobs?content=true

There's no global "search all Greenhouse jobs" endpoint - you ingest per company.
So this module takes a list of company slugs (which you maintain - e.g. companies
you actually want to apply to) and pulls their open roles.

Greenhouse also supports application submission via:
  POST https://boards-api.greenhouse.io/v1/boards/{company_slug}/jobs/{job_id}
(multipart form matching the job's `questions` schema) - this is what the
`applying` layer will use for ApplyType.api_submit candidates.
"""
from datetime import datetime
from typing import Iterable

import logging

import httpx

from app.models.job import SourcePlatform, ApplyType

logger = logging.getLogger(__name__)

GREENHOUSE_BASE = "https://boards-api.greenhouse.io/v1/boards"


def fetch_company_jobs(company_slug: str) -> list[dict]:
    """Fetch all open jobs for a single company's Greenhouse board."""
    url = f"{GREENHOUSE_BASE}/{company_slug}/jobs?content=true"
    resp = httpx.get(url, timeout=15)
    if resp.status_code != 200:
        logger.warning(f"Greenhouse board '{company_slug}' returned HTTP {resp.status_code}")
        return []
    data = resp.json()
    return data.get("jobs", [])


def normalize_job(company_slug: str, raw: dict) -> dict:
    """Convert a raw Greenhouse job dict into our common JobPosting schema."""
    location = (raw.get("location") or {}).get("name", "")
    return {
        "source": SourcePlatform.greenhouse,
        "source_job_id": str(raw["id"]),
        "apply_url": raw.get("absolute_url", ""),
        "apply_type": ApplyType.api_submit,  # Greenhouse supports programmatic submission
        "title": raw.get("title", ""),
        "company": company_slug,
        "location": location,
        "remote": "remote" in location.lower(),
        "jd_raw_text": raw.get("content", ""),  # HTML - strip in matching stage
        "posted_at": _parse_date(raw.get("updated_at")),
    }


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def fetch_jobs_for_companies(company_slugs: Iterable[str]) -> list[dict]:
    """Pull + normalize jobs across a list of Greenhouse company slugs."""
    results = []
    for slug in company_slugs:
        raw_jobs = fetch_company_jobs(slug)
        results.extend(normalize_job(slug, j) for j in raw_jobs)
    return results
