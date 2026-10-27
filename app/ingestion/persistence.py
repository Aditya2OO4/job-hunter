"""
Persistence: writes scored job dicts (from orchestrator.run_pipeline) into Postgres,
deduplicating on (source, source_job_id) via the DB unique constraint.
"""
import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.models.job import JobPosting, ApplicationStatus, Application

logger = logging.getLogger(__name__)


def _to_naive_utc(value: datetime | None) -> datetime | None:
    """DB columns are naive UTC; sources return a mix of aware and naive datetimes."""
    if value is not None and value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def upsert_job(db: Session, job: dict) -> JobPosting | None:
    """
    Insert a new JobPosting if it doesn't already exist (by source + source_job_id).
    If it exists, refresh the match_score/breakdown (JD or scoring logic may have
    changed) but never duplicate the row. Returns the JobPosting, or None if the
    job dict was malformed.
    """
    if not job.get("source_job_id"):
        return None

    existing = (
        db.query(JobPosting)
        .filter_by(source=job["source"], source_job_id=job["source_job_id"])
        .first()
    )

    passes = (job.get("match_score") or 0) >= settings.min_match_score_to_tailor

    if existing:
        existing.match_score = job.get("match_score")
        existing.match_breakdown = job.get("match_breakdown", {})
        # A job previously skipped may now pass (scoring logic / resume changed) -
        # promote it so it actually gets tailored instead of staying skipped forever.
        if passes:
            for app_row in existing.applications:
                if app_row.status == ApplicationStatus.skipped:
                    app_row.status = ApplicationStatus.matched
                    app_row.status_detail = None
        db.commit()
        return existing

    posting = JobPosting(
        source=job["source"],
        source_job_id=job["source_job_id"],
        apply_url=job["apply_url"],
        apply_type=job["apply_type"],
        title=job["title"],
        company=job["company"],
        location=job.get("location"),
        remote=job.get("remote", False),
        jd_raw_text=job["jd_raw_text"],
        jd_skills_extracted={"matched_skills": job.get("match_breakdown", {}).get("matched_skills", [])},
        posted_at=_to_naive_utc(job.get("posted_at")),
        match_score=job.get("match_score"),
        match_breakdown=job.get("match_breakdown", {}),
    )
    db.add(posting)
    try:
        db.commit()
        db.refresh(posting)
    except IntegrityError:
        db.rollback()
        # Race: another worker inserted it first - fetch and return that instead
        return (
            db.query(JobPosting)
            .filter_by(source=job["source"], source_job_id=job["source_job_id"])
            .first()
        )

    # Seed an Application row in "matched" or "skipped" state immediately,
    # so every job we ever see has a trackable status from the start.
    status = ApplicationStatus.matched if passes else ApplicationStatus.skipped
    app_row = Application(
        job_posting_id=posting.id,
        status=status,
        status_detail=None if passes else f"Below {settings.min_match_score_to_tailor:.0%} match threshold",
    )
    db.add(app_row)
    db.commit()

    return posting


def persist_pipeline_results(db: Session, scored_jobs: list[dict]) -> dict:
    """Bulk-persist a full orchestrator run. Returns summary counts."""
    inserted_or_updated = 0
    for job in scored_jobs:
        result = upsert_job(db, job)
        if result:
            inserted_or_updated += 1

    logger.info(f"Persisted {inserted_or_updated}/{len(scored_jobs)} jobs")
    return {"total_seen": len(scored_jobs), "persisted": inserted_or_updated}
