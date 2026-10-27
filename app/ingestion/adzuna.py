"""
Adzuna ingestion.

Adzuna is a job search aggregator with a free API (app_id + app_key required,
sign up at https://developer.adzuna.com/). Search is keyword + country based,
not company based - which is exactly what we want since Aditya doesn't target
specific companies, just skill/JD match.

Docs: https://developer.adzuna.com/docs/search
"""
import logging
from datetime import datetime

import httpx

from app.core.config import settings
from app.models.job import SourcePlatform, ApplyType

logger = logging.getLogger(__name__)

ADZUNA_BASE = "https://api.adzuna.com/v1/api/jobs"

# Search terms derived from resume_master.json skill taxonomy - edit/extend freely.
DEFAULT_SEARCH_TERMS = [
    "python developer",
    "fastapi developer",
    "machine learning engineer",
    "AI engineer",
    "LLM engineer",
    "backend developer python",
    "NLP engineer",
    "AI ML intern",
]


def search_jobs(query: str, country: str = "in", page: int = 1, results_per_page: int = 50) -> list[dict]:
    """Search Adzuna for a single keyword query. country='in' for India, 'gb', 'us' etc. also supported."""
    url = f"{ADZUNA_BASE}/{country}/search/{page}"
    params = {
        "app_id": settings.adzuna_app_id,
        "app_key": settings.adzuna_app_key,
        "what": query,
        "results_per_page": results_per_page,
        "content-type": "application/json",
    }
    resp = httpx.get(url, params=params, timeout=15)
    if resp.status_code != 200:
        return []
    return resp.json().get("results", [])


def normalize_job(raw: dict) -> dict:
    """Convert a raw Adzuna result into our common JobPosting schema."""
    location = (raw.get("location") or {}).get("display_name", "")
    return {
        "source": SourcePlatform.adzuna,
        "source_job_id": str(raw.get("id", "")),
        "apply_url": raw.get("redirect_url", ""),
        "apply_type": ApplyType.link_only,  # resolved later if redirect_url points to greenhouse/lever
        "title": raw.get("title", ""),
        "company": (raw.get("company") or {}).get("display_name", "Unknown"),
        "location": location,
        "remote": "remote" in location.lower() or "remote" in (raw.get("title") or "").lower(),
        "jd_raw_text": raw.get("description", ""),
        "posted_at": _parse_date(raw.get("created")),
    }


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def fetch_jobs(search_terms: list[str] | None = None, country: str = "in") -> list[dict]:
    """Pull + normalize jobs across all default (or given) search terms, deduped by source_job_id."""
    if not settings.adzuna_app_id or not settings.adzuna_app_key:
        logger.warning("ADZUNA_APP_ID/ADZUNA_APP_KEY not set - skipping Adzuna")
        return []
    terms = search_terms or DEFAULT_SEARCH_TERMS
    seen_ids = set()
    results = []
    for term in terms:
        for raw in search_jobs(term, country=country):
            job = normalize_job(raw)
            if job["source_job_id"] and job["source_job_id"] not in seen_ids:
                seen_ids.add(job["source_job_id"])
                results.append(job)
    return results
