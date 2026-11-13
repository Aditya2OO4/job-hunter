"""
RemoteOK ingestion.

RemoteOK exposes a public JSON feed of all current listings (no key/auth needed):
  https://remoteok.com/api

First element of the response is metadata (legal notice), skip it.
Each job has a "tags" array which maps nicely onto our skill taxonomy.
"""
import logging
import re
from datetime import datetime

import httpx

from app.models.job import SourcePlatform, ApplyType

logger = logging.getLogger(__name__)

REMOTEOK_URL = "https://remoteok.com/api"

HEADERS = {
    # RemoteOK blocks requests without a UA header
    "User-Agent": "Mozilla/5.0 (job-hunter personal project)"
}


def fetch_all_jobs() -> list[dict]:
    resp = httpx.get(REMOTEOK_URL, headers=HEADERS, timeout=15, follow_redirects=True)
    if resp.status_code != 200:
        logger.warning(f"RemoteOK returned HTTP {resp.status_code}")
        return []
    data = resp.json()
    # First item is a legal/metadata blob, not a job
    return [j for j in data if isinstance(j, dict) and j.get("id")]


def normalize_job(raw: dict) -> dict:
    tags = raw.get("tags") or []
    jd_text = (raw.get("description") or "") + "\n\nTags: " + ", ".join(map(str, tags))
    return {
        "source": SourcePlatform.remoteok,
        "source_job_id": str(raw.get("id", "")),
        "apply_url": raw.get("apply_url") or raw.get("url", ""),
        "apply_type": ApplyType.link_only,
        "title": raw.get("position", ""),
        "company": raw.get("company", "Unknown"),
        "location": raw.get("location") or "Remote",
        "remote": True,  # RemoteOK is remote-only by definition
        "remote_region": raw.get("location") or "",
        "jd_raw_text": jd_text,
        "posted_at": _parse_date(raw.get("date")),
    }


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


# Skill keywords from resume_master.json to filter the firehose down to relevant roles
RELEVANT_TAGS = {
    "python", "machine-learning", "ai", "nlp", "backend", "data-science",
    "fastapi", "ml", "llm", "deep-learning", "api"
}


# Whole-word title match - plain substring checks matched "ai" in "Retail" and
# "ml" in "HTML", letting unrelated roles through.
RELEVANT_TITLE_RE = re.compile(r"\b(python|ml|ai|llm|nlp|machine learning|data scien\w*)\b", re.IGNORECASE)


def _is_relevant(raw: dict) -> bool:
    tags = {str(t).lower() for t in raw.get("tags") or []}
    return bool(tags & RELEVANT_TAGS) or bool(RELEVANT_TITLE_RE.search(raw.get("position") or ""))


def fetch_jobs(filter_to_relevant: bool = True) -> list[dict]:
    raw_jobs = fetch_all_jobs()
    if filter_to_relevant:
        raw_jobs = [j for j in raw_jobs if _is_relevant(j)]
    return [normalize_job(j) for j in raw_jobs]
