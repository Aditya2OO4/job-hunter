"""
Hard fit filters, applied on top of the 0-1 score.

The score only measures skill/text overlap, so a "Senior Python Engineer, 8+
years" posting scores well for an early-career candidate. These filters reject
roles the candidate can't realistically get, before any tailoring or applying.
"""
import html
import re

from app.core.config import settings

# "3+ years", "2-4 years", "minimum of 5 yrs", "5 years' experience"
_YEARS_RE = re.compile(
    r"(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*\d{1,2}\s*)?(?:\+\s*)?(?:years?|yrs?)\b",
    re.IGNORECASE,
)
# Only count a years figure if the sentence is about experience, not e.g. "founded 10 years ago".
_EXPERIENCE_CONTEXT_RE = re.compile(r"experience|exp\b|working with|background|proven", re.IGNORECASE)


def _csv(value: str) -> list[str]:
    return [v.strip().lower() for v in (value or "").split(",") if v.strip()]


def _strip_html(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", text or ""))


def required_years(jd_text: str) -> int | None:
    """Lowest 'N years of experience' figure stated in the JD (the stated minimum), else None."""
    text = _strip_html(jd_text)
    found = []
    for m in _YEARS_RE.finditer(text):
        window = text[max(0, m.start() - 80): m.end() + 80]
        if _EXPERIENCE_CONTEXT_RE.search(window):
            found.append(int(m.group(1)))
    return min(found) if found else None


def _title_has_keyword(title: str, keyword: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(keyword) + r"(?![a-z0-9])", title.lower()) is not None


def check_fit(job: dict) -> tuple[bool, str | None]:
    """Returns (ok, reason). reason is set only when ok is False."""
    title = job.get("title") or ""

    for kw in _csv(settings.exclude_title_keywords):
        if _title_has_keyword(title, kw):
            return False, f"Title contains excluded keyword '{kw}'"

    years = required_years(job.get("jd_raw_text") or "")
    if years is not None and years > settings.max_years_experience:
        return False, f"Requires {years}+ years experience (max {settings.max_years_experience})"

    allowed = _csv(settings.allowed_locations)
    if allowed and not job.get("remote"):
        loc = (job.get("location") or "").lower()
        if not any(a in loc for a in allowed):
            return False, f"Location '{job.get('location') or 'unknown'}' not in allowed locations"

    return True, None
