"""
url_resolver: inspects apply_url returned by aggregators (Adzuna/Jooble/RemoteOK)
to detect if it actually points to a Greenhouse- or Lever-hosted application page.

This matters because aggregators normally only give us ApplyType.link_only,
but a large fraction of their listed jobs are *actually* hosted on Greenhouse
or Lever underneath - which DO support programmatic application submission.
Detecting this lets us upgrade more jobs from "notify me" to "auto-apply"
without Aditya ever having to maintain a company list himself.
"""
import logging
import re
from urllib.parse import urlparse

import httpx

from app.models.job import SourcePlatform, ApplyType
from app.ingestion import greenhouse, lever

logger = logging.getLogger(__name__)

# A company board is the same for every job on it, so fetch each board once per
# pipeline run instead of once per aggregator result (that was the slow part).
_board_cache: dict[tuple[str, str], list[dict]] = {}


def clear_cache() -> None:
    _board_cache.clear()


def _cached_board(platform: SourcePlatform, slug: str) -> list[dict]:
    key = (platform.value, slug)
    if key not in _board_cache:
        fetch = greenhouse.fetch_company_jobs if platform == SourcePlatform.greenhouse else lever.fetch_company_jobs
        _board_cache[key] = fetch(slug)
    return _board_cache[key]


GREENHOUSE_PATTERNS = [
    r"boards\.greenhouse\.io/([a-zA-Z0-9\-]+)/jobs/(\d+)",
    r"job-boards\.greenhouse\.io/([a-zA-Z0-9\-]+)/jobs/(\d+)",
]
LEVER_PATTERNS = [
    r"jobs\.lever\.co/([a-zA-Z0-9\-]+)/([a-zA-Z0-9\-]+)",
]


def parse_ats_url(apply_url: str) -> tuple[SourcePlatform, str, str] | None:
    """Returns (platform, company_slug, job_id) if apply_url is a Greenhouse/Lever page, else None."""
    if not apply_url:
        return None
    for pattern in GREENHOUSE_PATTERNS:
        m = re.search(pattern, apply_url)
        if m:
            return SourcePlatform.greenhouse, m.group(1), m.group(2)
    for pattern in LEVER_PATTERNS:
        m = re.search(pattern, apply_url)
        if m:
            return SourcePlatform.lever, m.group(1), m.group(2)
    return None


def resolve(apply_url: str) -> dict | None:
    """
    If apply_url matches a known ATS pattern, fetch the canonical structured
    posting and return an upgraded job dict (with api_submit apply_type).
    Returns None if no match - caller should keep the original link_only job.
    """
    parsed = parse_ats_url(apply_url)
    if not parsed:
        return None

    platform, slug, job_id = parsed
    if platform == SourcePlatform.greenhouse:
        for raw in _cached_board(platform, slug):
            if str(raw.get("id")) == job_id:
                return greenhouse.normalize_job(slug, raw)
        return None

    for raw in _cached_board(platform, slug):
        if raw.get("id") == job_id:
            return lever.normalize_job(slug, raw)
    return None


def upgrade_job_if_possible(job: dict) -> dict:
    """
    Given a normalized job dict (any source), try to resolve it to a richer
    Greenhouse/Lever posting. If successful, merges in the better apply_type
    and jd_raw_text while preserving the original source/source_job_id for
    dedup purposes (so we don't create a duplicate JobPosting row).
    """
    try:
        resolved = resolve(job.get("apply_url", ""))
    except Exception as e:
        # One flaky ATS board must not abort the whole ingestion run.
        logger.warning(f"ATS resolution failed for {job.get('apply_url')}: {e}")
        return job
    if not resolved:
        return job

    job["apply_type"] = resolved["apply_type"]
    # Prefer the richer/cleaner JD text from the canonical ATS if longer
    if len(resolved.get("jd_raw_text", "")) > len(job.get("jd_raw_text", "")):
        job["jd_raw_text"] = resolved["jd_raw_text"]
    job["_resolved_ats_source"] = resolved["source"]
    job["_resolved_ats_job_id"] = resolved["source_job_id"]
    return job


# --- Aggregator redirect links -------------------------------------------------
# Adzuna/Jooble hand out their own redirect links (www.adzuna.in/land/ad/...) rather than
# the employer's page, so parse_ats_url never matches them and they never reach auto-submit.

AGGREGATOR_HOSTS = ("adzuna.", "jooble.")
_ATS_LINK_RE = re.compile(
    r"https?://(?:job-boards|boards)\.greenhouse\.io/[a-zA-Z0-9\-]+/jobs/\d+"
    r"|https?://jobs\.lever\.co/[a-zA-Z0-9\-]+/[a-zA-Z0-9\-]+"
)


def is_aggregator_url(url: str) -> bool:
    host = urlparse(url or "").netloc.lower()
    return any(part in host for part in AGGREGATOR_HOSTS)


def resolve_redirect(url: str, timeout: float = 10.0) -> str | None:
    """
    Follow an aggregator link to the employer's page. Returns the first Greenhouse/Lever URL
    found (after HTTP redirects, or linked from the landing page), else the final non-aggregator
    URL, else None. Never raises.
    """
    try:
        resp = httpx.get(url, follow_redirects=True, timeout=timeout,
                         headers={"User-Agent": "Mozilla/5.0 (job-hunter)"})
    except Exception as e:
        logger.info(f"Could not follow {url}: {e}")
        return None
    final = str(resp.url)
    if parse_ats_url(final):
        return final
    m = _ATS_LINK_RE.search(resp.text or "")
    if m:
        return m.group(0)
    return None if is_aggregator_url(final) else final
