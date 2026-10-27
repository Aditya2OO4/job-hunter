"""
Celery app + tasks. Run with:
  celery -A celery_worker worker --beat --loglevel=info

This wires the full loop:
  1. ingest_and_score: pull all sources, resolve ATS upgrades, score, persist
  2. tailor_matched_jobs: generate resumes for any 'matched' Application (>=50%)
  3. run_applications: attempt apply for any 'tailored' Application
Scheduled every 30 min by default - adjust beat_schedule below as desired.
"""
import logging

from celery import Celery
from celery.schedules import crontab

from app.core.config import settings
from app.core.db import SessionLocal
from app.ingestion.orchestrator import run_pipeline
from app.ingestion.persistence import persist_pipeline_results
from app.tailoring.orchestrator import tailor_for_job
from app.applying.orchestrator import run_applying_pass
from app.models.job import JobPosting, Application, ApplicationStatus

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

celery_app = Celery("job_hunter", broker=settings.redis_url, backend=settings.redis_url)

celery_app.conf.beat_schedule = {
    "ingest-and-score-every-30-min": {
        "task": "celery_worker.ingest_and_score",
        "schedule": crontab(minute="*/30"),
    },
    "tailor-matched-jobs-every-15-min": {
        "task": "celery_worker.tailor_matched_jobs",
        "schedule": crontab(minute="*/15"),
    },
    "run-applications-every-15-min": {
        "task": "celery_worker.run_applications",
        "schedule": crontab(minute="5-59/15"),  # offset from tailoring so resumes exist first
    },
}


@celery_app.task(name="celery_worker.ingest_and_score", time_limit=300, soft_time_limit=240)
def ingest_and_score():
    scored_jobs = run_pipeline()
    db = SessionLocal()
    try:
        summary = persist_pipeline_results(db, scored_jobs)
        logger.info(f"ingest_and_score summary: {summary}")
        return summary
    finally:
        db.close()


@celery_app.task(name="celery_worker.tailor_matched_jobs")
def tailor_matched_jobs(limit: int = 50):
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
    db = SessionLocal()
    try:
        return run_applying_pass(db, limit=limit)
    finally:
        db.close()
