"""
Single place that turns resume_master.json's candidate block into the values
used on application forms, so API submit and browser autofill can't disagree
(they previously resolved the email differently).
"""
import logging
from dataclasses import dataclass

from app.core.config import settings
from app.matching.scorer import load_resume_master

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Candidate:
    full_name: str
    first_name: str
    last_name: str
    email: str
    phone: str
    linkedin: str | None  # None unless it is a real URL
    github: str | None


def _url_or_none(value: str | None) -> str | None:
    value = (value or "").strip()
    return value if value.lower().startswith(("http://", "https://")) else None


def get_candidate() -> Candidate:
    raw = load_resume_master()["candidate"]
    parts = raw["name"].split()
    email = (raw.get("email") or settings.notify_email_to or "").strip()
    if not email:
        logger.warning("No candidate.email in resume_master.json and NOTIFY_EMAIL_TO unset - forms will have no email")
    linkedin = _url_or_none(raw.get("linkedin"))
    if raw.get("linkedin") and not linkedin:
        logger.warning(f"candidate.linkedin is not a URL ({raw.get('linkedin')!r}) - omitting it from resumes/forms")
    return Candidate(
        full_name=raw["name"],
        first_name=parts[0],
        last_name=" ".join(parts[1:]),
        email=email,
        phone=raw.get("phone", ""),
        linkedin=linkedin,
        github=_url_or_none(raw.get("github")),
    )
