"""
Ashby ingestion.

Ashby publishes a public per-company board API (no key):
  https://api.ashbyhq.com/posting-api/job-board/{company_slug}

One call returns every listed job with its full description, location, remote flag and
publish date. Apply is link-only: Ashby has no public submit endpoint.
"""
import logging

import httpx

from app.ingestion.common import company_name, parse_dt
from app.models.job import ApplyType, SourcePlatform

logger = logging.getLogger(__name__)

ASHBY_BASE = "https://api.ashbyhq.com/posting-api/job-board"


def fetch_company_jobs(company_slug: str) -> list[dict]:
    resp = httpx.get(f"{ASHBY_BASE}/{company_slug}", timeout=30)
    if resp.status_code != 200:
        logger.warning(f"Ashby board '{company_slug}' returned HTTP {resp.status_code}")
        return []
    return [j for j in resp.json().get("jobs", []) if j.get("isListed", True)]


def _locations(raw: dict) -> list[str]:
    primary = raw.get("location") or ""
    secondary = [s.get("location", "") if isinstance(s, dict) else str(s) for s in raw.get("secondaryLocations") or []]
    return [loc for loc in [primary, *secondary] if loc]


def normalize_job(company_slug: str, raw: dict, preferred_location: str | None = None) -> dict:
    """preferred_location lets the caller surface the posting's Indian office when it has several."""
    locations = _locations(raw)
    location = preferred_location or (locations[0] if locations else "")
    workplace = (raw.get("workplaceType") or "").lower()
    return {
        "source": SourcePlatform.ashby,
        "source_job_id": str(raw.get("id", "")),
        "apply_url": raw.get("applyUrl") or raw.get("jobUrl", ""),
        "apply_type": ApplyType.link_only,
        "title": raw.get("title", ""),
        "company": company_name(company_slug),
        "location": location,
        "remote": bool(raw.get("isRemote")) or workplace == "remote",
        "jd_raw_text": raw.get("descriptionHtml") or raw.get("descriptionPlain", ""),
        "posted_at": parse_dt(raw.get("publishedAt")),
    }
