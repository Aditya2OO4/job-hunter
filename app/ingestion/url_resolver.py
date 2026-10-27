"""
url_resolver: inspects apply_url returned by aggregators (Adzuna/Jooble/RemoteOK)
to detect if it actually points to a Greenhouse- or Lever-hosted application page.

This matters because aggregators normally only give us ApplyType.link_only,
but a large fraction of their listed jobs are *actually* hosted on Greenhouse
or Lever underneath - which DO support programmatic application submission.
Detecting this lets us upgrade more jobs from "notify me" to "auto-apply"
without Aditya ever having to maintain a company list himself.
"""
import re

from app.models.job import SourcePlatform, ApplyType
from app.ingestion import greenhouse, lever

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
        for raw in greenhouse.fetch_company_jobs(slug):
            if str(raw.get("id")) == job_id:
                return greenhouse.normalize_job(slug, raw)
        return None

    return lever.fetch_single_posting(slug, job_id)


def upgrade_job_if_possible(job: dict) -> dict:
    """
    Given a normalized job dict (any source), try to resolve it to a richer
    Greenhouse/Lever posting. If successful, merges in the better apply_type
    and jd_raw_text while preserving the original source/source_job_id for
    dedup purposes (so we don't create a duplicate JobPosting row).
    """
    resolved = resolve(job.get("apply_url", ""))
    if not resolved:
        return job

    job["apply_type"] = resolved["apply_type"]
    # Prefer the richer/cleaner JD text from the canonical ATS if longer
    if len(resolved.get("jd_raw_text", "")) > len(job.get("jd_raw_text", "")):
        job["jd_raw_text"] = resolved["jd_raw_text"]
    job["_resolved_ats_source"] = resolved["source"]
    job["_resolved_ats_job_id"] = resolved["source_job_id"]
    return job
