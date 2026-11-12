"""
Lever ingestion.

Like Greenhouse, Lever has no global search - only per-company:
  https://api.lever.co/v0/postings/{company_slug}?mode=json

Since Aditya doesn't target specific companies, this module is primarily used
via url_resolver.py: when an aggregator (Adzuna/Jooble/RemoteOK) returns an
apply_url that resolves to a Lever-hosted page, we extract the slug and pull
fresh structured data (and enable api_submit) instead of just treating it as
a dumb link.
"""
from datetime import datetime

import logging

import httpx

from app.models.job import SourcePlatform, ApplyType

logger = logging.getLogger(__name__)

LEVER_BASE = "https://api.lever.co/v0/postings"


def fetch_company_jobs(company_slug: str) -> list[dict]:
    url = f"{LEVER_BASE}/{company_slug}?mode=json"
    resp = httpx.get(url, timeout=15)
    if resp.status_code != 200:
        logger.warning(f"Lever board '{company_slug}' returned HTTP {resp.status_code}")
        return []
    return resp.json()


def normalize_job(company_slug: str, raw: dict) -> dict:
    categories = raw.get("categories", {})
    location = categories.get("location", "")
    return {
        "source": SourcePlatform.lever,
        "source_job_id": str(raw.get("id", "")),
        "apply_url": raw.get("applyUrl") or raw.get("hostedUrl", ""),
        "apply_type": ApplyType.api_submit,  # Lever supports a postings POST endpoint for applications
        "title": raw.get("text", ""),
        "company": company_slug,
        "location": location,
        "remote": "remote" in location.lower(),
        "jd_raw_text": raw.get("descriptionPlain") or raw.get("description", ""),
        "posted_at": _parse_date(raw.get("createdAt")),
    }


def _parse_date(value) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromtimestamp(int(value) / 1000)
    except (ValueError, TypeError):
        return None


def fetch_single_posting(company_slug: str, posting_id: str) -> dict | None:
    """Fetch one specific posting by id - used when url_resolver detects a Lever-hosted link."""
    jobs = fetch_company_jobs(company_slug)
    for j in jobs:
        if j.get("id") == posting_id:
            return normalize_job(company_slug, j)
    return None
