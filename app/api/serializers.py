"""Turns ORM rows into the JSON the dashboard consumes."""
import html
import re
from datetime import datetime, timezone
from pathlib import Path

from app.core.config import settings
from app.matching.scorer import load_resume_master
from app.models.job import Application, ApplicationEvent, ApplicationStatus, JobPosting, PullRun, PullRunJob, ResumeVersion
from app.tailoring.pdf_generator import OUTPUT_DIR

APPLIED_STATUSES = (ApplicationStatus.auto_applied, ApplicationStatus.applied_confirmed)
NEEDS_ACTION_STATUSES = (ApplicationStatus.awaiting_user_review, ApplicationStatus.manual_needed)
# The "Applied" tab also lists rejected: a rejection is the outcome of an application.
APPLIED_VIEW_STATUSES = APPLIED_STATUSES + (ApplicationStatus.rejected,)

RESUME_ROOT = Path(OUTPUT_DIR).resolve()
UPLOAD_DIR = RESUME_ROOT / "uploads"


def iso(dt: datetime | None) -> str | None:
    """DB datetimes are naive UTC; mark them as such so the browser converts to local time."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.isoformat() + "Z"


def to_naive_utc(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def clean_jd_text(raw: str, limit: int = 20000) -> str:
    """
    Job descriptions arrive as plain text, HTML, or HTML-escaped HTML (Greenhouse).
    Return readable plain text. The dashboard also escapes it on render; this just
    makes it legible.
    """
    text = html.unescape(raw or "")
    text = re.sub(r"(?i)<\s*(br|/p|/div|/li|/h[1-6])\s*/?>", "\n", text)
    text = re.sub(r"(?i)<\s*li[^>]*>", "- ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n\s*(\n\s*)+", "\n\n", text)
    return text.strip()[:limit]


def resolve_pdf(rv: ResumeVersion) -> Path | None:
    """The PDF's real path, only if it exists and lives inside the resume directory."""
    if not rv.pdf_path:
        return None
    path = Path(rv.pdf_path).resolve()
    if not path.is_relative_to(RESUME_ROOT) or not path.is_file():
        return None
    return path


def resume_summary(rv: ResumeVersion | None, company: str | None = None) -> dict | None:
    if rv is None:
        return None
    origin = rv.origin or "tailored"
    name = rv.label or (f"Tailored for {company}" if company else "Tailored resume")
    return {
        "id": rv.id,
        "name": name,
        "origin": origin,
        "created_at": iso(rv.created_at),
        "has_pdf": resolve_pdf(rv) is not None,
        "job_posting_id": rv.job_posting_id,
    }


EVENT_LABELS = {
    "matched": "Matched",
    "tailored": "Resume tailored",
    "auto_applied": "Applied automatically",
    "awaiting_user_review": "Form autofilled, waiting for you",
    "manual_needed": "Needs a manual apply",
    "applied_confirmed": "Marked as applied",
    "rejected": "Rejected",
    "skipped": "Skipped",
}


def event_summary(ev: ApplicationEvent) -> dict:
    status = ev.status.value if ev.status else None
    return {
        "kind": ev.kind,
        "status": status,
        "label": "Emailed you" if ev.kind == "notified" else EVENT_LABELS.get(status, status or ev.kind),
        "detail": ev.detail,
        "at": iso(ev.created_at),
    }


def job_row(job: JobPosting, app: Application | None, rv: ResumeVersion | None, rv_company: str | None) -> dict:
    breakdown = job.match_breakdown or {}
    return {
        "id": job.id,
        "title": job.title,
        "company": job.company,
        "location": job.location,
        "remote": bool(job.remote),
        "source": job.source.value,
        "apply_url": job.apply_url,
        "score": job.match_score,
        "matched_skills": breakdown.get("matched_skills", []),
        "fetched_at": iso(job.fetched_at),
        "posted_at": iso(job.posted_at),
        "application_id": app.id if app else None,
        "status": app.status.value if app else ApplicationStatus.matched.value,
        "status_detail": app.status_detail if app else None,
        "notes": app.notes if app else None,
        "applied_at": iso(app.applied_at) if app else None,
        "notified_at": iso(app.notified_at) if app else None,
        "resume": resume_summary(rv, rv_company),
    }


def pull_run(run: PullRun, counts: dict) -> dict:
    stats = run.stats or {}
    return {
        "id": run.id,
        "started_at": iso(run.started_at),
        "counts": counts,
        "total": sum(counts.values()),
        "pulled": stats.get("pulled"),
        "rejected_by_filter": stats.get("rejected_by_filter", {}),
        "per_source": stats.get("per_source", {}),
    }


def pull_job(row: PullRunJob, status: ApplicationStatus | None) -> dict:
    return {
        "id": row.id,
        "job_id": row.job_posting_id,  # set when the job was saved, so it has a detail drawer
        "bucket": row.bucket,
        "title": row.title,
        "company": row.company,
        "location": row.location,
        "remote": bool(row.remote),
        "source": row.source,
        "apply_url": row.apply_url,
        "posted_at": iso(row.posted_at),
        "score": row.match_score,
        "matched_skills": row.matched_skills or [],
        "note": row.note,
        "status": status.value if status else None,
        # A saved job waiting in "matched", or an over-cap one we still hold the text of.
        "can_tailor": status == ApplicationStatus.matched or (row.job_posting_id is None and bool(row.snapshot)),
    }


_bullet_index_cache: dict | None = None


def bullet_index() -> dict:
    """bullet id -> {original, entry, section} from resume_master.json."""
    global _bullet_index_cache
    if _bullet_index_cache is None:
        master = load_resume_master()
        index = {}
        for section in ("experience", "academic_projects", "personal_projects"):
            for entry in master.get(section, []):
                for b in entry.get("bullets", []):
                    index[b["id"]] = {"original": b["text"], "entry": entry["title"], "section": section}
        _bullet_index_cache = index
    return _bullet_index_cache


def thresholds() -> dict:
    return {"tailor": settings.min_match_score_to_tailor, "apply": settings.min_match_score_to_apply}
