"""
Lever ingestion.

Like Greenhouse, Lever has no global search - only per-company:
  https://api.lever.co/v0/postings/{company_slug}?mode=json

Fed by the board list in company_boards.py, and by url_resolver: when an aggregator
(Adzuna/Jooble/RemoteOK) returns an apply_url that resolves to a Lever-hosted page, the
slug is extracted and fresh structured data pulled instead of treating it as a dumb link.
"""
import logging

import httpx

from app.ingestion.common import company_name, parse_dt
from app.models.job import ApplyType, SourcePlatform

logger = logging.getLogger(__name__)

LEVER_BASE = "https://api.lever.co/v0/postings"


def fetch_company_jobs(company_slug: str) -> list[dict]:
    resp = httpx.get(f"{LEVER_BASE}/{company_slug}", params={"mode": "json"}, timeout=30)
    if resp.status_code != 200:
        logger.warning(f"Lever board '{company_slug}' returned HTTP {resp.status_code}")
        return []
    data = resp.json()
    return data if isinstance(data, list) else []


def _description(raw: dict) -> str:
    """Opening paragraph + the requirement/responsibility lists + closing text - the part that names skills and years."""
    parts = [raw.get("descriptionPlain") or raw.get("description", "")]
    for block in raw.get("lists") or []:
        parts.append(f"{block.get('text', '')}:\n{block.get('content', '')}")
    parts.append(raw.get("additionalPlain") or raw.get("additional", ""))
    return "\n".join(p for p in parts if p)


def normalize_job(company_slug: str, raw: dict) -> dict:
    categories = raw.get("categories") or {}
    location = categories.get("location") or ", ".join(categories.get("allLocations") or [])
    workplace = (raw.get("workplaceType") or "").lower()
    return {
        "source": SourcePlatform.lever,
        "source_job_id": str(raw.get("id", "")),
        "apply_url": raw.get("applyUrl") or raw.get("hostedUrl", ""),
        "apply_type": ApplyType.api_submit,  # Lever supports a postings POST endpoint for applications
        "title": raw.get("text", ""),
        "company": company_name(company_slug),
        "location": location,
        "remote": workplace == "remote" or "remote" in location.lower(),
        "jd_raw_text": _description(raw),
        "posted_at": parse_dt(raw.get("createdAt")),
    }


def fetch_single_posting(company_slug: str, posting_id: str) -> dict | None:
    """Fetch one specific posting by id - used when url_resolver detects a Lever-hosted link."""
    jobs = fetch_company_jobs(company_slug)
    for j in jobs:
        if j.get("id") == posting_id:
            return normalize_job(company_slug, j)
    return None
