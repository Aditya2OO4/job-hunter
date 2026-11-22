"""
Hard fit filters, applied on top of the 0-1 score.

The score only measures skill/experience overlap, so a "Senior Python Engineer, 8+
years" posting can still score well for an early-career candidate. These filters
reject roles the candidate can't realistically get or apply to: too senior, too old,
or in the wrong place - before any tailoring or applying.

Every rejection reason starts with a fixed word (Title / Requires / Posted / Location /
Remote) so run summaries can count rejections by kind.
"""
import html
import re
from datetime import datetime, timezone

from app.core.config import settings
from app.matching.skills import parse_jd

# "3+ years", "2-4 years", "minimum of 5 yrs", "5 years' experience"
_YEARS_RE = re.compile(
    r"(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*\d{1,2}\s*)?(?:\+\s*)?(?:years?|yrs?)\b",
    re.IGNORECASE,
)
# Only count a years figure if the sentence is about experience, not e.g. "founded 10 years ago".
_EXPERIENCE_CONTEXT_RE = re.compile(r"experience|exp\b|working with|background|proven", re.IGNORECASE)

# Remote-region wording that means "you can work from India".
_OPEN_REMOTE_RE = re.compile(
    r"worldwide|anywhere|global|international|any country|all countries|apac|asia|india|"
    r"pune|mumbai|hyderabad|bangalore|bengaluru|delhi|noida|gurgaon|gurugram|chennai|kolkata",
    re.IGNORECASE,
)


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


def title_family(title: str) -> str | None:
    """'target' (AI/ML/Python/backend/FDE), 'generic' (engineer/developer/intern ...) or None (not our field)."""
    if re.search(settings.target_title_pattern, title, re.IGNORECASE):
        return "target"
    if re.search(settings.generic_title_pattern, title, re.IGNORECASE):
        return "generic"
    return None


_MIN_JD_CHARS = 50  # shorter than this we can't tell what the job is, so a generic title gets the benefit of the doubt


def _field_signals(jd: str) -> int:
    """How many different Python/backend/AI terms the description uses."""
    return len({m.group(0).lower() for m in re.finditer(settings.generic_jd_pattern, jd, re.IGNORECASE)})


def check_role(job: dict) -> tuple[bool, str | None]:
    """Is this a job in the candidate's field? Target titles pass; generic titles need the JD to say so."""
    title = job.get("title") or ""
    for kw in _csv(settings.offtopic_title_keywords):
        if _title_has_keyword(title, kw):
            return False, f"Title is off-topic ('{kw}')"
    family = title_family(title)
    if family is None:
        return False, "Title is not a target role"
    if family == "generic":
        jd = _strip_html(job.get("jd_raw_text") or "")
        if len(jd.strip()) >= _MIN_JD_CHARS and _field_signals(jd) < settings.min_generic_jd_hits:
            return False, "Generic title and the description is not about Python/backend/AI work"
    return True, None


def check_degree(job: dict) -> tuple[bool, str | None]:
    """Drop jobs that demand a master's/PhD with no bachelor's option - the candidate holds a B.E."""
    jd = job.get("jd_raw_text") or ""
    if not re.search(r"master|ph\.?\s?d|doctorate|\bmsc\b|\bm\.?tech\b", jd, re.IGNORECASE):
        return True, None
    degrees = parse_jd(jd)["degrees"]
    if degrees and "bachelors" not in degrees:
        return False, "Requires a " + " / ".join(sorted(degrees)).replace("masters", "master's").replace("phd", "PhD") + " degree"
    return True, None


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def age_in_days(posted_at: datetime | None, now: datetime | None = None) -> float | None:
    if posted_at is None:
        return None
    now = now or datetime.now(timezone.utc)
    return (now - _as_utc(posted_at)).total_seconds() / 86400


def check_recent(job: dict, now: datetime | None = None) -> tuple[bool, str | None]:
    """Posted within MAX_JOB_AGE_DAYS. A posting with no date at all is kept (we can't tell)."""
    age = age_in_days(job.get("posted_at"), now)
    if age is not None and age > settings.max_job_age_days:
        return False, f"Posted {int(age)} days ago (max {settings.max_job_age_days})"
    return True, None


def is_priority_location(job: dict) -> bool:
    loc = (job.get("location") or "").lower()
    return any(p in loc for p in _csv(settings.priority_locations))


def check_location(job: dict) -> tuple[bool, str | None]:
    loc = job.get("location") or ""
    if job.get("remote"):
        if not settings.remote_worldwide_only:
            return True, None
        region = (job.get("remote_region") or "").strip()
        if not region:
            # ATS boards put the region in the location text: "Remote - US", "Remote, Canada".
            region = re.sub(r"(?i)\b(remote|fully|work from home|wfh|hybrid)\b", " ", loc).strip(" -,;()/")
            region = re.sub(r"\s*[-,;/()]+\s*", " ", region).strip()
        if region and not _OPEN_REMOTE_RE.search(region):
            return False, f"Remote role limited to '{region}'"
        return True, None

    allowed = _csv(settings.allowed_locations)
    if allowed and not any(a in loc.lower() for a in allowed):
        return False, f"Location '{loc or 'unknown'}' not in allowed locations"
    return True, None


def check_fit(job: dict, now: datetime | None = None) -> tuple[bool, str | None]:
    """Returns (ok, reason). reason is set only when ok is False."""
    title = job.get("title") or ""

    for kw in _csv(settings.exclude_title_keywords):
        if _title_has_keyword(title, kw):
            return False, f"Title contains excluded keyword '{kw}'"

    ok, reason = check_role(job)
    if not ok:
        return False, reason

    ok, reason = check_recent(job, now)
    if not ok:
        return False, reason

    ok, reason = check_location(job)
    if not ok:
        return False, reason

    years = required_years(job.get("jd_raw_text") or "")
    if years is not None and years > settings.max_years_experience:
        return False, f"Requires {years}+ years experience (max {settings.max_years_experience})"

    return check_degree(job)


def reason_kind(reason: str | None) -> str:
    """'Title contains ...' -> 'title' (first word, for counting rejections)."""
    return (reason or "other").split(" ", 1)[0].lower()
