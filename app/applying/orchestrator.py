"""
Applying orchestrator: given a tailored job (ResumeVersion already generated),
attempts the appropriate application strategy based on ApplyType, falling back
gracefully and ALWAYS notifying Aditya by email when his manual click is needed
- per his explicit instruction: "apply wherever possible, if you cannot submit
by any reason notify me, I will click submit myself".
"""
import logging

from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.config import settings
from app.models.job import JobPosting, Application, ApplicationStatus, ApplyType, SourcePlatform
from app.applying import api_submitters, browser_autofill
from app.ingestion.url_resolver import is_aggregator_url, parse_ats_url, resolve_redirect
from app.notify import email_notifier

logger = logging.getLogger(__name__)


def apply_to_job(db: Session, application: Application) -> Application:
    # Re-read the row: if another run already handled it between our query and
    # now, do nothing rather than apply twice.
    db.refresh(application)
    if application.status != ApplicationStatus.tailored:
        logger.info(f"Application {application.id} is {application.status.value}, not tailored - skipping")
        return application

    job = application.job_posting
    resume_path = None
    if application.resume_version_id:
        from app.models.job import ResumeVersion
        rv = db.query(ResumeVersion).filter_by(id=application.resume_version_id).first()
        resume_path = rv.pdf_path if rv else None

    if not resume_path:
        application.status = ApplicationStatus.manual_needed
        application.status_detail = "No tailored resume found - cannot apply"
        db.commit()
        return application

    # Tailored (>= tailor threshold) but below the apply threshold: don't submit
    # anything on the candidate's behalf, just send the link + tailored resume.
    if (job.match_score or 0) < settings.min_match_score_to_apply:
        detail = (
            f"Match score {job.match_score:.0%} is below the auto-apply threshold "
            f"({settings.min_match_score_to_apply:.0%}) - tailored resume ready at {resume_path}"
        )
        return _mark_manual_needed(db, job, application, detail, resume_path)

    # --- Tier 1: API auto-submit (Greenhouse / Lever) ---
    # Opt-in: these endpoints need the employer's API key, so unauthenticated
    # attempts are rejected and just add a doomed request before autofill.
    if settings.enable_api_submit and job.apply_type == ApplyType.api_submit:
        success, detail = _attempt_api_submit(job, resume_path)
        if success:
            application.status = ApplicationStatus.auto_applied
            application.status_detail = detail
            application.applied_at = utcnow()
            db.commit()
            if not email_notifier.digest_mode():  # in digest mode it goes in the daily summary
                email_notifier.notify_auto_applied(job, application)
            return application
        else:
            logger.info(f"API submit failed for job {job.id}, falling back to autofill: {detail}")
            # fall through to Tier 2

    # Aggregator redirect links (Adzuna/Jooble) hide the employer's page; follow them once
    # so a Greenhouse/Lever posting underneath can reach auto-submit and autofill.
    if is_aggregator_url(job.apply_url) and (real_url := resolve_redirect(job.apply_url)):
        logger.info(f"Job {job.id}: aggregator link resolved to {real_url}")
        job.apply_url = real_url
        db.commit()

    # --- Tier 1b: browser auto-submit (opt-in), Greenhouse/Lever forms only ---
    if settings.auto_submit and (ats := parse_ats_url(job.apply_url)):
        outcome, detail = browser_autofill.submit_application(_form_url(job.apply_url, ats[0]), resume_path)
        if outcome == "submitted":
            application.status = ApplicationStatus.auto_applied
            application.status_detail = detail
            application.applied_at = utcnow()
            db.commit()
            if not email_notifier.digest_mode():
                email_notifier.notify_auto_applied(job, application)
            return application
        if outcome == "unconfirmed":
            # It may have gone through; do not autofill again, tell the user to check.
            return _mark_manual_needed(db, job, application, detail, resume_path)
        logger.info(f"Auto-submit not possible for job {job.id}: {detail}")
        # fall through to Tier 2

    # --- Tier 2: Browser autofill, human clicks submit ---
    success, detail = browser_autofill.autofill_application(job.apply_url, resume_path)
    if success:
        application.status = ApplicationStatus.awaiting_user_review
        application.status_detail = detail
        db.commit()
        _notify_manual(db, job, application, detail, resume_path)
        return application

    # --- Tier 3: Nothing automatable, just notify with link ---
    return _mark_manual_needed(db, job, application, detail, resume_path)


def _form_url(apply_url: str, platform: SourcePlatform) -> str:
    """Lever shows the form on /apply, not on the posting page."""
    if platform == SourcePlatform.lever and not apply_url.rstrip("/").endswith("/apply"):
        return apply_url.split("?")[0].rstrip("/") + "/apply"
    return apply_url


def _mark_manual_needed(
    db: Session, job: JobPosting, application: Application, detail: str, resume_path: str | None = None
) -> Application:
    application.status = ApplicationStatus.manual_needed
    application.status_detail = detail
    db.commit()
    _notify_manual(db, job, application, detail, resume_path)
    return application


def _notify_manual(
    db: Session, job: JobPosting, application: Application, detail: str, resume_path: str | None = None
) -> None:
    if email_notifier.digest_mode():
        return  # notified_at stays empty; the daily digest picks this job up
    # Only record notified_at if the email actually went out, so a broken SMTP
    # config is visible in the DB instead of looking like the user was told.
    if email_notifier.notify_manual_action_needed(job, application, detail, resume_path):
        application.notified_at = utcnow()
        db.commit()


def _attempt_api_submit(job: JobPosting, resume_path: str) -> tuple[bool, str]:
    # Dispatch on the apply_url rather than job.source: most api_submit jobs are
    # aggregator results (source=adzuna/jooble/remoteok) that url_resolver
    # upgraded because their link points at a Greenhouse/Lever page.
    parsed = parse_ats_url(job.apply_url)
    if not parsed:
        return False, f"Could not parse an ATS company/job id from apply_url ({job.apply_url})"

    platform, slug, job_id = parsed
    if platform == SourcePlatform.greenhouse:
        return api_submitters.submit_greenhouse(slug, job_id, resume_path)
    return api_submitters.submit_lever(slug, job_id, resume_path)


def run_applying_pass(db: Session, limit: int = 50) -> dict:
    """
    Pulls all Applications in 'tailored' status (resume ready, not yet attempted)
    and runs apply_to_job on each. Called by the Celery task.
    """
    candidates = (
        db.query(Application)
        .filter(Application.status == ApplicationStatus.tailored)
        .limit(limit)
        .all()
    )

    results = {"auto_applied": 0, "awaiting_user_review": 0, "manual_needed": 0}
    for application in candidates:
        try:
            updated = apply_to_job(db, application)
        except Exception as e:
            logger.exception(f"Apply failed for application {application.id}")
            db.rollback()
            updated = _mark_manual_needed(
                db, application.job_posting, application, f"Apply attempt crashed: {e}"
            )
        results[updated.status.value] = results.get(updated.status.value, 0) + 1

    logger.info(f"Applying pass complete: {results}")
    return results
