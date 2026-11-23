"""
Celery app + tasks. Run with:
  celery -A celery_worker worker --beat --loglevel=info

This wires the full loop:
  1. ingest_and_score: pull all sources, filter, score, keep the best 15 new jobs, persist
  2. tailor_matched_jobs: generate resumes for any 'matched' Application (>=50%)
  3. run_applications: attempt apply for any 'tailored' Application
  4. send_digest: with NOTIFY_MODE=digest, one daily email instead of one per job
Ingestion runs every 6 hours; tailoring/applying poll every 15 min. Adjust beat_schedule below.
"""
import logging

from celery import Celery
from celery.schedules import crontab

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.locks import task_lock
from app.ingestion.orchestrator import run_pipeline
from app.ingestion.persistence import make_known_checker, persist_pipeline_results, record_pull_run
from app.tailoring.orchestrator import tailor_for_job
from app.applying.orchestrator import run_applying_pass
from app.models.job import JobPosting, Application, ApplicationStatus
from app.notify.digest import send_digest as build_and_send_digest

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

celery_app = Celery("job_hunter", broker=settings.redis_url, backend=settings.redis_url)

def _digest_schedule():
    """crontab for DIGEST_TIME_UTC ("HH:MM"); a malformed value falls back to the default."""
    try:
        hour, minute = (int(part) for part in settings.digest_time_utc.split(":"))
        return crontab(minute=minute, hour=hour)
    except ValueError:
        logger.warning(f"Bad DIGEST_TIME_UTC {settings.digest_time_utc!r}; using 03:30")
        return crontab(minute=30, hour=3)


celery_app.conf.beat_schedule = {
    # Each run keeps at most MAX_JOBS_PER_RUN (15) new jobs, so a few runs a day
    # is plenty and keeps the Groq token budget safe.
    "ingest-and-score-every-6-hours": {
        "task": "celery_worker.ingest_and_score",
        "schedule": crontab(minute=0, hour="*/6"),
    },
    "tailor-matched-jobs-every-15-min": {
        "task": "celery_worker.tailor_matched_jobs",
        "schedule": crontab(minute="*/15"),
    },
    "run-applications-every-15-min": {
        "task": "celery_worker.run_applications",
        "schedule": crontab(minute="5-59/15"),  # offset from tailoring so resumes exist first
    },
    # Does nothing unless NOTIFY_MODE=digest.
    "send-daily-digest": {
        "task": "celery_worker.send_digest",
        "schedule": _digest_schedule(),
    },
}


# The pipeline stops resolving ATS upgrades at settings.ingest_deadline_seconds
# (200s) and still scores + persists everything, so these limits are a backstop,
# not the normal exit path.
@celery_app.task(name="celery_worker.ingest_and_score", time_limit=900, soft_time_limit=780)
def ingest_and_score():
    with task_lock("ingest_and_score") as acquired:
        if not acquired:
            return {"skipped": "already running"}
        db = SessionLocal()
        try:
            listing: list = []
            scored_jobs, stats = run_pipeline(is_known=make_known_checker(db), listing=listing)
            summary = {**persist_pipeline_results(db, scored_jobs), "pipeline": stats}
            summary["pull_run_id"] = record_pull_run(db, stats, listing).id
            logger.info(f"ingest_and_score summary: {summary}")
            return summary
        finally:
            db.close()


@celery_app.task(name="celery_worker.tailor_matched_jobs")
def tailor_matched_jobs(limit: int = settings.max_jobs_per_run):
    with task_lock("tailor_matched_jobs") as acquired:
        if not acquired:
            return {"skipped": "already running"}
        return _tailor_matched_jobs(limit)


def _tailor_matched_jobs(limit: int):
    db = SessionLocal()
    try:
        matched_apps = (
            db.query(Application)
            .filter(Application.status == ApplicationStatus.matched)
            .limit(limit)
            .all()
        )
        tailored_count = 0
        for app_row in matched_apps:
            job = db.query(JobPosting).filter_by(id=app_row.job_posting_id).first()
            if not job:
                continue
            try:
                if tailor_for_job(db, job):
                    tailored_count += 1
                else:
                    # Below the (possibly raised) threshold: stop re-picking it every run.
                    app_row.status = ApplicationStatus.skipped
                    app_row.status_detail = "Below match threshold at tailoring time"
                    db.commit()
            except Exception as e:
                # Don't let one bad job (PDF/LLM/DB error) abort the whole batch,
                # and take it out of 'matched' so it isn't retried every run.
                logger.exception(f"Tailoring failed for job {job.id}")
                db.rollback()
                app_row.status = ApplicationStatus.manual_needed
                app_row.status_detail = f"Tailoring failed: {e}"
                db.commit()
        logger.info(f"tailor_matched_jobs: {tailored_count}/{len(matched_apps)} tailored")
        return {"tailored": tailored_count, "candidates": len(matched_apps)}
    finally:
        db.close()


@celery_app.task(name="celery_worker.run_applications")
def run_applications(limit: int = 50):
    # The lock is what prevents two overlapping runs from submitting the same
    # application twice.
    with task_lock("run_applications") as acquired:
        if not acquired:
            return {"skipped": "already running"}
        db = SessionLocal()
        try:
            return run_applying_pass(db, limit=limit)
        finally:
            db.close()


@celery_app.task(name="celery_worker.send_digest")
def send_digest():
    with task_lock("send_digest") as acquired:
        if not acquired:
            return {"skipped": "already running"}
        db = SessionLocal()
        try:
            return build_and_send_digest(db)
        finally:
            db.close()
