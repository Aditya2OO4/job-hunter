"""
Persistence: writes scored job dicts (from orchestrator.run_pipeline) into Postgres,
deduplicating on (source, source_job_id) via the DB unique constraint.
"""
import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.core.clock import utcnow
from app.core.config import settings
from app.ingestion.dedup import make_dedup_key
from app.models.job import (
    JobPosting, ApplicationStatus, Application, PullRun, PullRunJob, SourcePlatform,
)

logger = logging.getLogger(__name__)


def _to_naive_utc(value: datetime | None) -> datetime | None:
    """DB columns are naive UTC; sources return a mix of aware and naive datetimes."""
    if value is not None and value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def make_known_checker(db: Session):
    """
    Returns is_known(job) -> bool: True if the job is already in the DB, either under the
    same (source, source_job_id) or as the same company+title seen via another source.
    One query up front, so repeat runs only ever score postings they haven't seen.
    """
    rows = db.query(JobPosting.source, JobPosting.source_job_id, JobPosting.dedup_key).all()
    ids = {(source, source_job_id) for source, source_job_id, _ in rows}
    keys = {key for _, _, key in rows if key}

    def is_known(job: dict) -> bool:
        if (job["source"], job.get("source_job_id")) in ids:
            return True
        key = make_dedup_key(job.get("company", ""), job.get("title", ""))
        return key is not None and key in keys

    return is_known


def _skip_detail(job: dict) -> str:
    return job.get("skip_reason") or f"Below {settings.min_match_score_to_tailor:.0%} match threshold"


def _passes(job: dict) -> bool:
    # run_pipeline sets "passes" (score AND fit filters); fall back to score alone
    # for callers that persist hand-built dicts.
    if "passes" in job:
        return bool(job["passes"])
    return (job.get("match_score") or 0) >= settings.min_match_score_to_tailor


def upsert_job(db: Session, job: dict) -> tuple[JobPosting | None, str]:
    """
    Insert a new JobPosting unless it already exists, either under the same
    (source, source_job_id) or - via dedup_key - as the same company+title seen
    through another source (so one role is never applied to twice).

    Returns (posting, outcome) where outcome is one of
    "new", "updated", "duplicate", "invalid".
    """
    if not job.get("source_job_id"):
        return None, "invalid"

    passes = _passes(job)

    existing = (
        db.query(JobPosting)
        .filter_by(source=job["source"], source_job_id=job["source_job_id"])
        .first()
    )

    if existing:
        existing.match_score = job.get("match_score")
        existing.match_breakdown = job.get("match_breakdown", {})
        if existing.dedup_key is None:
            existing.dedup_key = make_dedup_key(existing.company, existing.title)
        for app_row in existing.applications:
            # Re-sync only rows that haven't been acted on yet. A job previously
            # skipped may now pass (scoring/resume/filters changed) and vice versa;
            # anything already tailored/applied is left alone.
            if passes and app_row.status == ApplicationStatus.skipped:
                app_row.status = ApplicationStatus.matched
                app_row.status_detail = None
            elif not passes and app_row.status == ApplicationStatus.matched:
                app_row.status = ApplicationStatus.skipped
                app_row.status_detail = _skip_detail(job)
        db.commit()
        return existing, "updated"

    dedup_key = make_dedup_key(job.get("company", ""), job.get("title", ""))
    if dedup_key:
        twin = db.query(JobPosting).filter_by(dedup_key=dedup_key).first()
        if twin:
            logger.info(
                f"Duplicate of existing job {twin.id} ({job['source'].value}:{job['source_job_id']}) - not re-inserting"
            )
            return twin, "duplicate"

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
        dedup_key=dedup_key,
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
        # Race: another worker inserted it first - fetch and return that instead.
        # If nothing is there, the error was something else (e.g. a NOT NULL
        # violation) and must surface rather than be counted as a duplicate.
        winner = (
            db.query(JobPosting)
            .filter_by(source=job["source"], source_job_id=job["source_job_id"])
            .first()
        )
        if winner is None:
            raise
        return winner, "duplicate"

    # Seed an Application row in "matched" or "skipped" state immediately,
    # so every job we ever see has a trackable status from the start.
    app_row = Application(
        job_posting_id=posting.id,
        status=ApplicationStatus.matched if passes else ApplicationStatus.skipped,
        status_detail=None if passes else _skip_detail(job),
    )
    db.add(app_row)
    db.commit()

    return posting, "new"


def record_pull_run(db: Session, stats: dict, listing: list[dict]) -> PullRun:
    """
    Save this run's full review list (see run_pipeline's `listing`) so the Pulls page can
    show every relevant job found at that date and time. Call after persist_pipeline_results
    so jobs that were saved can be linked to their job_postings row.
    """
    saved = {
        (source, source_job_id): job_id
        for job_id, source, source_job_id in db.query(
            JobPosting.id, JobPosting.source, JobPosting.source_job_id
        ).filter(JobPosting.source_job_id.in_([e["source_job_id"] for e in listing if e.get("source_job_id")]))
    }
    run = PullRun(started_at=utcnow(), stats=json.loads(json.dumps(stats, default=str)))
    for e in listing:
        run.jobs.append(PullRunJob(
            job_posting_id=saved.get((SourcePlatform(e["source"]), e.get("source_job_id"))),
            bucket=e["bucket"],
            source=e["source"],
            title=e["title"],
            company=e["company"],
            location=e.get("location"),
            remote=e.get("remote", False),
            apply_url=e["apply_url"],
            posted_at=_to_naive_utc(e.get("posted_at")),
            match_score=e.get("match_score"),
            matched_skills=e.get("matched_skills", []),
            note=e.get("note"),
            snapshot=json.loads(json.dumps(e["snapshot"], default=str)) if e.get("snapshot") else None,
        ))
    db.add(run)
    # Postings that old are filtered out of every pull, so their snapshots can never be tailored.
    cutoff = utcnow() - timedelta(days=settings.max_job_age_days)
    stale = db.query(PullRun.id).filter(PullRun.started_at < cutoff)
    db.query(PullRunJob).filter(PullRunJob.run_id.in_(stale), PullRunJob.snapshot.isnot(None)).update(
        {PullRunJob.snapshot: None}, synchronize_session=False
    )
    db.commit()
    return run


def persist_pipeline_results(db: Session, scored_jobs: list[dict]) -> dict:
    """Bulk-persist a full orchestrator run. Returns summary counts."""
    counts = {"new": 0, "updated": 0, "duplicate": 0, "invalid": 0, "failed": 0}
    for job in scored_jobs:
        try:
            _, outcome = upsert_job(db, job)
        except Exception:
            # One bad row (bad data, DB hiccup) must not discard the rest of the run.
            logger.exception(f"Failed to persist job {job.get('source_job_id')}")
            db.rollback()
            outcome = "failed"
        counts[outcome] += 1

    logger.info(f"Persisted {len(scored_jobs)} jobs: {counts}")
    return {"total_seen": len(scored_jobs), **counts}
