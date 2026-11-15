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
from app.ingestion.common import SourceAuthError
from app.models.job import SourcePlatform, ApplyType

logger = logging.getLogger(__name__)

ADZUNA_BASE = "https://api.adzuna.com/v1/api/jobs"

# Search terms derived from resume_master.json skill taxonomy - edit/extend freely.
DEFAULT_SEARCH_TERMS = [
    "python developer",
    "backend developer python",
    "fastapi developer",
    "machine learning engineer",
    "AI engineer",
    "generative AI engineer",
    "LLM engineer",
    "NLP engineer",
    "forward deployed engineer",
    "AI ML intern",
    "python developer fresher",
]


def configured_terms() -> list[str]:
    """SEARCH_TERMS from .env if set, else DEFAULT_SEARCH_TERMS."""
    terms = [t.strip() for t in settings.search_terms.split(",") if t.strip()]
    return terms or DEFAULT_SEARCH_TERMS


def search_jobs(query: str, country: str = "in", page: int = 1, results_per_page: int = 50) -> list[dict]:
    """Search Adzuna for a single keyword query. country='in' for India, 'gb', 'us' etc. also supported."""
    url = f"{ADZUNA_BASE}/{country}/search/{page}"
    params = {
        "app_id": settings.adzuna_app_id,
        "app_key": settings.adzuna_app_key,
        "what": query,
        "results_per_page": results_per_page,
        "max_days_old": settings.max_job_age_days,
        "sort_by": "date",
        "content-type": "application/json",
    }
    resp = httpx.get(url, params=params, timeout=15)
    if resp.status_code in (401, 403):
        raise SourceAuthError(f"Adzuna rejected the credentials (HTTP {resp.status_code}) - check ADZUNA_APP_ID / ADZUNA_APP_KEY")
    if resp.status_code != 200:
        # 429 = rate limited - must be visible, not look like "no jobs".
        logger.warning(f"Adzuna '{query}' page {page} returned HTTP {resp.status_code}: {resp.text[:200]}")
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


def fetch_jobs(search_terms: list[str] | None = None, country: str = "in", pages: int = 2) -> list[dict]:
    """Pull + normalize jobs across all default (or given) search terms, deduped by source_job_id."""
    if not settings.adzuna_app_id or not settings.adzuna_app_key:
        logger.warning("ADZUNA_APP_ID/ADZUNA_APP_KEY not set - skipping Adzuna")
        return []
    terms = search_terms or configured_terms()
    seen_ids = set()
    results = []
    for term in terms:
        for page in range(1, pages + 1):
            try:
                page_results = search_jobs(term, country=country, page=page)
            except SourceAuthError:
                raise  # every other term would fail the same way
            except Exception as e:
                logger.warning(f"Adzuna '{term}' page {page} failed: {e}")
                break  # skip this term only; the other terms still run
            if not page_results:
                break
            for raw in page_results:
                job = normalize_job(raw)
                if job["source_job_id"] and job["source_job_id"] not in seen_ids:
                    seen_ids.add(job["source_job_id"])
                    results.append(job)
    logger.info(f"Adzuna: {len(results)} unique jobs across {len(terms)} terms")
    return results
