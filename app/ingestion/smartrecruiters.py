"""
SmartRecruiters ingestion.

SmartRecruiters publishes a public, keyless posting API per company:
  https://api.smartrecruiters.com/v1/companies/{company_id}/postings?country=in
  https://api.smartrecruiters.com/v1/companies/{company_id}/postings/{posting_id}

The list call can filter by country server-side, so a board with thousands of jobs
(Bosch) only returns its Indian ones. The list has title, location and release date
but no description; the detail call has the description sections. Apply is link-only.
"""
import logging
from html import escape

from app.ingestion.common import get_json, parse_dt
from app.models.job import ApplyType, SourcePlatform

logger = logging.getLogger(__name__)

SMARTRECRUITERS_BASE = "https://api.smartrecruiters.com/v1/companies"
PAGE_SIZE = 100
MAX_PAGES = 8  # 800 postings per board is more than any single run will read

# Description sections in reading order; the company blurb is skipped (it's boilerplate).
_SECTIONS = ("jobDescription", "qualifications", "additionalInformation")


def fetch_company_postings(company_id: str, country: str = "in") -> list[dict]:
    """The company's open postings in one country, without descriptions. Raises on HTTP errors."""
    postings: list[dict] = []
    for page in range(MAX_PAGES):
        data = get_json(
            f"{SMARTRECRUITERS_BASE}/{company_id}/postings",
            params={"country": country, "limit": PAGE_SIZE, "offset": page * PAGE_SIZE},
        )
        batch = data.get("content", [])
        postings.extend(batch)
        if len(postings) >= data.get("totalFound", 0) or not batch:
            break
    return postings


def fetch_posting_detail(company_id: str, posting_id: str) -> dict | None:
    try:
        return get_json(f"{SMARTRECRUITERS_BASE}/{company_id}/postings/{posting_id}")
    except Exception as e:  # one unreadable posting shouldn't drop the rest of the board
        logger.warning(f"SmartRecruiters posting {company_id}/{posting_id} failed: {e}")
        return None


def _location(raw: dict) -> str:
    loc = raw.get("location") or {}
    # fullLocation looks like "Bengaluru, , India" when the region is empty
    parts = [p.strip() for p in (loc.get("fullLocation") or "").split(",") if p.strip()]
    return ", ".join(parts) or ", ".join(p for p in (loc.get("city"), (loc.get("country") or "").upper()) if p)


def _description(raw: dict) -> str:
    sections = ((raw.get("jobAd") or {}).get("sections")) or {}
    blocks = []
    for key in _SECTIONS:
        section = sections.get(key) or {}
        if section.get("text"):
            blocks.append(f"<h3>{escape(section.get('title') or '')}</h3>{section['text']}")
    return "\n".join(blocks)


def normalize_job(company_id: str, raw: dict) -> dict:
    """Convert a SmartRecruiters posting (list entry, or detail merged over it) into our JobPosting schema."""
    posting_id = str(raw.get("id", ""))
    loc = raw.get("location") or {}
    return {
        "source": SourcePlatform.smartrecruiters,
        "source_job_id": posting_id,
        "apply_url": raw.get("postingUrl") or f"https://jobs.smartrecruiters.com/{company_id}/{posting_id}",
        "apply_type": ApplyType.link_only,
        "title": raw.get("name", ""),
        "company": (raw.get("company") or {}).get("name") or company_id,
        "location": _location(raw),
        "remote": bool(loc.get("remote")),
        "jd_raw_text": _description(raw),
        "posted_at": parse_dt(raw.get("releasedDate")),
    }
