"""
Keyless remote-job sources: Remotive, Himalayas, Jobicy, We Work Remotely.

All four publish a free public API/RSS feed meant for exactly this use - no key, no
scraping of pages that forbid it. Each job gets `remote_region` (who the employer will
hire) so the location filter can tell "Worldwide" from "US only".

Terms of use worth respecting: Remotive and Jobicy ask for attribution and light
traffic, which is why every call goes through the disk cache in common.py.
"""
import logging
import re
import time
import xml.etree.ElementTree as ET

from app.ingestion.common import get_json, get_text, parse_dt
from app.models.job import ApplyType, SourcePlatform

logger = logging.getLogger(__name__)

HIMALAYAS_TERMS = [
    "python developer", "machine learning engineer", "ai engineer", "llm engineer", "backend engineer",
    "forward deployed engineer", "generative ai", "data scientist",
]
REMOTIVE_CATEGORIES = ["software-dev", "data"]
WWR_FEEDS = [
    "remote-programming-jobs",
    "remote-back-end-programming-jobs",
    "remote-full-stack-programming-jobs",
]


def _region_text(value) -> str:
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value)
    return str(value or "")


# --- Remotive ------------------------------------------------------------------------

def normalize_remotive(raw: dict) -> dict:
    region = raw.get("candidate_required_location") or ""
    return {
        "source": SourcePlatform.remotive,
        "source_job_id": str(raw.get("id", "")),
        "apply_url": raw.get("url", ""),
        "apply_type": ApplyType.link_only,
        "title": raw.get("title", ""),
        "company": raw.get("company_name") or "Unknown",
        "location": region or "Remote",
        "remote": True,
        "remote_region": region,
        "jd_raw_text": raw.get("description", ""),
        "posted_at": parse_dt(raw.get("publication_date")),
    }


def fetch_remotive() -> list[dict]:
    jobs: dict[str, dict] = {}
    for category in REMOTIVE_CATEGORIES:
        data = get_json("https://remotive.com/api/remote-jobs", {"category": category, "limit": 100}, ttl=6 * 3600)
        for raw in data.get("jobs", []):
            job = normalize_remotive(raw)
            if job["source_job_id"]:
                jobs[job["source_job_id"]] = job
    return list(jobs.values())


# --- Himalayas -----------------------------------------------------------------------

def normalize_himalayas(raw: dict) -> dict:
    region = _region_text(raw.get("locationRestrictions"))
    return {
        "source": SourcePlatform.himalayas,
        "source_job_id": str(raw.get("guid") or raw.get("applicationLink") or ""),
        "apply_url": raw.get("applicationLink") or raw.get("guid", ""),
        "apply_type": ApplyType.link_only,
        "title": raw.get("title", ""),
        "company": raw.get("companyName") or "Unknown",
        "location": region or "Worldwide",
        "remote": True,
        "remote_region": region or "Worldwide",  # empty restriction list = hires anywhere
        "jd_raw_text": raw.get("description") or raw.get("excerpt", ""),
        "posted_at": parse_dt(raw.get("pubDate")),
    }


def fetch_himalayas() -> list[dict]:
    jobs: dict[str, dict] = {}
    for term in HIMALAYAS_TERMS:
        data = get_json("https://himalayas.app/jobs/api/search", {"q": term, "sort": "recent"}, ttl=3 * 3600)
        for raw in data.get("jobs", []):
            job = normalize_himalayas(raw)
            if job["source_job_id"]:
                jobs[job["source_job_id"]] = job
        time.sleep(0.4)
    return list(jobs.values())


# --- Jobicy --------------------------------------------------------------------------

def normalize_jobicy(raw: dict) -> dict:
    region = _region_text(raw.get("jobGeo"))
    return {
        "source": SourcePlatform.jobicy,
        "source_job_id": str(raw.get("id", "")),
        "apply_url": raw.get("url", ""),
        "apply_type": ApplyType.link_only,
        "title": raw.get("jobTitle", ""),
        "company": raw.get("companyName") or "Unknown",
        "location": region or "Remote",
        "remote": True,
        "remote_region": region,
        "jd_raw_text": raw.get("jobDescription") or raw.get("jobExcerpt", ""),
        "posted_at": parse_dt(raw.get("pubDate")),
    }


def fetch_jobicy() -> list[dict]:
    jobs: dict[str, dict] = {}
    for geo in ("anywhere", "apac"):
        data = get_json("https://jobicy.com/api/v2/remote-jobs", {"count": 50, "geo": geo, "industry": "dev"}, ttl=6 * 3600)
        for raw in data.get("jobs", []):
            job = normalize_jobicy(raw)
            if job["source_job_id"]:
                jobs[job["source_job_id"]] = job
    return list(jobs.values())


# --- We Work Remotely (RSS) ----------------------------------------------------------

def normalize_wwr(item: ET.Element) -> dict:
    title_text = (item.findtext("title") or "").strip()
    company, _, role = title_text.partition(": ")
    if not role:
        company, role = "Unknown", title_text
    link = (item.findtext("link") or item.findtext("guid") or "").strip()
    region = (item.findtext("region") or "").strip()
    return {
        "source": SourcePlatform.weworkremotely,
        "source_job_id": (item.findtext("guid") or link).strip(),
        "apply_url": link,
        "apply_type": ApplyType.link_only,
        "title": role.strip(),
        "company": company.strip() or "Unknown",
        "location": region or "Remote",
        "remote": True,
        "remote_region": region,
        "jd_raw_text": item.findtext("description") or "",
        "posted_at": parse_dt(item.findtext("pubDate")),
    }


def fetch_weworkremotely() -> list[dict]:
    jobs: dict[str, dict] = {}
    for feed in WWR_FEEDS:
        try:
            xml = get_text(f"https://weworkremotely.com/categories/{feed}.rss", ttl=3 * 3600)
        except Exception as e:  # one dead feed must not lose the others
            logger.warning(f"WeWorkRemotely feed {feed} failed: {e}")
            continue
        root = ET.fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", xml))
        for item in root.iter("item"):
            job = normalize_wwr(item)
            if job["source_job_id"]:
                jobs[job["source_job_id"]] = job
    return list(jobs.values())
