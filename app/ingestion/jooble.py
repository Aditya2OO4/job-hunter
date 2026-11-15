"""
Jooble ingestion.

Jooble is a job search aggregator with a free API (signup at https://jooble.org/api/about).
POST-based keyword search, returns aggregated listings from many underlying boards
including company ATS pages (Greenhouse/Lever/Workable often show up in results).

Docs: https://jooble.org/api/about
"""
import logging
from datetime import datetime, timedelta, timezone

import httpx

from app.core.config import settings
from app.ingestion.common import SourceAuthError
from app.models.job import SourcePlatform, ApplyType
from app.ingestion.adzuna import DEFAULT_SEARCH_TERMS

logger = logging.getLogger(__name__)

JOOBLE_URL_TEMPLATE = "https://jooble.org/api/{key}"


def search_jobs(query: str, location: str = "India", page: int = 1) -> list[dict]:
    url = JOOBLE_URL_TEMPLATE.format(key=settings.jooble_api_key)
    since = (datetime.now(timezone.utc) - timedelta(days=settings.max_job_age_days)).strftime("%Y-%m-%d")
    payload = {"keywords": query, "location": location, "page": str(page), "datecreatedfrom": since}
    resp = httpx.post(url, json=payload, timeout=10)
    if resp.status_code in (401, 403):
        raise SourceAuthError(f"Jooble rejected the credentials (HTTP {resp.status_code}) - check JOOBLE_API_KEY")
    if resp.status_code != 200:
        logger.warning(f"Jooble '{query}' page {page} returned HTTP {resp.status_code}: {resp.text[:200]}")
        return []
    return resp.json().get("jobs", [])


def normalize_job(raw: dict) -> dict:
    # Jooble doesn't give a stable numeric id consistently - derive one from the link
    job_id = raw.get("id") or raw.get("link", "")
    return {
        "source": SourcePlatform.jooble,
        "source_job_id": str(job_id),
        "apply_url": raw.get("link", ""),
        "apply_type": ApplyType.link_only,
        "title": raw.get("title", ""),
        "company": raw.get("company", "Unknown"),
        "location": raw.get("location", ""),
        "remote": "remote" in (raw.get("location") or "").lower() or "remote" in (raw.get("title") or "").lower(),
        "jd_raw_text": raw.get("snippet", ""),
        "posted_at": _parse_date(raw.get("updated")),
    }


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def fetch_jobs(search_terms: list[str] | None = None, location: str = "India", pages: int = 2) -> list[dict]:
    if not settings.jooble_api_key:
        logger.warning("JOOBLE_API_KEY not set - skipping Jooble")
        return []
    terms = search_terms or DEFAULT_SEARCH_TERMS
    seen_ids = set()
    results = []
    for term in terms:
        for page in range(1, pages + 1):
            try:
                page_results = search_jobs(term, location=location, page=page)
            except SourceAuthError:
                raise  # every other term would fail the same way
            except Exception as e:
                logger.warning(f"Jooble '{term}' page {page} failed: {e}")
                break  # skip this term only; the other terms still run
            if not page_results:
                break
            for raw in page_results:
                job = normalize_job(raw)
                if job["source_job_id"] and job["source_job_id"] not in seen_ids:
                    seen_ids.add(job["source_job_id"])
                    results.append(job)
    logger.info(f"Jooble: {len(results)} unique jobs across {len(terms)} terms")
    return results
