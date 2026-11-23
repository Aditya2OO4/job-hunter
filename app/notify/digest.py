"""
Daily digest: one email listing every job that needs you, instead of one email per job.

Active when NOTIFY_MODE=digest. The applying pass then stays quiet and leaves
application.notified_at empty; send_digest() collects those applications, sends them
in a single email with the tailored resumes attached, and stamps notified_at on exactly
the jobs it listed. If the email can't be sent, nothing is stamped and tomorrow's digest
carries them.
"""
import logging
import os

from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.config import settings
from app.models.job import Application, ApplicationStatus, JobPosting, ResumeVersion
from app.notify import email_notifier

logger = logging.getLogger(__name__)

S = ApplicationStatus
NEEDS_YOU = (S.awaiting_user_review, S.manual_needed)
MAX_LISTED = 50  # keeps the email readable; anything beyond rolls into the next digest


def _pending(db: Session) -> list[tuple[Application, JobPosting, str | None]]:
    rows = (
        db.query(Application, JobPosting, ResumeVersion.pdf_path)
        .join(JobPosting, JobPosting.id == Application.job_posting_id)
        .outerjoin(ResumeVersion, ResumeVersion.id == Application.resume_version_id)
        .filter(Application.notified_at.is_(None), Application.status.in_((*NEEDS_YOU, S.auto_applied)))
        .order_by(JobPosting.match_score.desc())
        .limit(MAX_LISTED)
        .all()
    )
    return [(a, j, p) for a, j, p in rows]


def _job_block(job: JobPosting, app_row: Application, attached: bool) -> str:
    lines = [
        f"- {job.title} @ {job.company} ({job.location or 'location n/a'}), "
        f"match {round((job.match_score or 0) * 100)}%",
        f"  Apply: {job.apply_url}",
    ]
    if app_row.status_detail:
        lines.append(f"  Note: {app_row.status_detail}")
    if attached:
        lines.append("  Tailored resume: attached")
    return "\n".join(lines)


def build_digest(rows: list[tuple[Application, JobPosting, str | None]]) -> tuple[str, str, list[str]]:
    """Returns (subject, body, resume paths to attach)."""
    needs = [(a, j, p) for a, j, p in rows if a.status in NEEDS_YOU]
    done = [(a, j, p) for a, j, p in rows if a.status == S.auto_applied]

    attach_paths: list[str] = []
    blocks = []
    for app_row, job, pdf in needs:
        attached = bool(pdf) and os.path.isfile(pdf) and len(attach_paths) < settings.digest_max_attachments
        if attached:
            attach_paths.append(pdf)
        blocks.append(_job_block(job, app_row, attached))

    parts = []
    if needs:
        parts.append(
            f"{len(needs)} job(s) need your click. Open each link and apply; the tailored resume "
            "is attached where one was made (the rest are in the dashboard, Resumes tab).\n\n" + "\n\n".join(blocks)
        )
    if done:
        parts.append(
            f"{len(done)} application(s) were submitted for you:\n\n"
            + "\n\n".join(_job_block(j, a, False) for a, j, _ in done)
        )
    parts.append(f"Dashboard: http://{settings.dashboard_host}:{settings.dashboard_port}/#/action")

    subject = f"[Job Hunter] Daily digest: {len(needs)} need you" + (f", {len(done)} applied" if done else "")
    return subject, "\n\n".join(parts), attach_paths


def send_digest(db: Session) -> dict:
    if not email_notifier.digest_mode():
        return {"skipped": "NOTIFY_MODE is not 'digest'"}
    rows = _pending(db)
    if not rows:
        return {"sent": False, "jobs": 0}

    subject, body, attach = build_digest(rows)
    if not email_notifier._send_email(subject, body, attach):
        return {"sent": False, "jobs": len(rows), "error": "email not sent"}

    now = utcnow()
    for app_row, _, _ in rows:
        app_row.notified_at = now
    db.commit()
    logger.info(f"Digest sent: {len(rows)} jobs, {len(attach)} resumes attached")
    return {"sent": True, "jobs": len(rows), "attachments": len(attach)}
