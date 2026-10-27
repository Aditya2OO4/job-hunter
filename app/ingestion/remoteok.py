"""
RemoteOK ingestion.

RemoteOK exposes a public JSON feed of all current listings (no key/auth needed):
  https://remoteok.com/api

First element of the response is metadata (legal notice), skip it.
Each job has a "tags" array which maps nicely onto our skill taxonomy.
"""
from datetime import datetime

import httpx

from app.models.job import SourcePlatform, ApplyType

REMOTEOK_URL = "https://remoteok.com/api"

HEADERS = {
    # RemoteOK blocks requests without a UA header
    "User-Agent": "Mozilla/5.0 (job-hunter personal project)"
}


def fetch_all_jobs() -> list[dict]:
    resp = httpx.get(REMOTEOK_URL, headers=HEADERS, timeout=15, follow_redirects=True)
    if resp.status_code != 200:
        return []
    data = resp.json()
    # First item is a legal/metadata blob, not a job
    return [j for j in data if isinstance(j, dict) and j.get("id")]


def normalize_job(raw: dict) -> dict:
    tags = raw.get("tags", [])
    jd_text = raw.get("description", "") + "\n\nTags: " + ", ".join(tags)
    return {
        "source": SourcePlatform.remoteok,
        "source_job_id": str(raw.get("id", "")),
        "apply_url": raw.get("apply_url") or raw.get("url", ""),
        "apply_type": ApplyType.link_only,
        "title": raw.get("position", ""),
        "company": raw.get("company", "Unknown"),
        "location": raw.get("location", "Remote"),
        "remote": True,  # RemoteOK is remote-only by definition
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


def fetch_jobs(filter_to_relevant: bool = True) -> list[dict]:
    raw_jobs = fetch_all_jobs()
    normalized = [normalize_job(j) for j in raw_jobs]
    if not filter_to_relevant:
        return normalized
    return [
        j for j in normalized
        if any(tag.lower() in RELEVANT_TAGS for tag in (j["jd_raw_text"].lower().split()))
        or "python" in j["title"].lower()
        or "ml" in j["title"].lower()
        or "ai" in j["title"].lower()
    ]
