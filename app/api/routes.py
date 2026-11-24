"""
Dashboard JSON API.

One Application row exists per job. "Applied" means status auto_applied (the
pipeline submitted it) or applied_confirmed (you submitted it and marked it
here). Either way application.resume_version_id records exactly which resume
that application used.
"""
import csv
import io
import logging
import threading
import uuid
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session, aliased

from app.api import serializers as ser
from app.core.clock import utcnow
from app.core.db import get_db
from app.ingestion.persistence import upsert_job
from app.models.job import (
    Application, ApplicationEvent, ApplicationStatus, ApplyType, JobPosting, PullRun, PullRunJob, ResumeVersion,
    SourcePlatform,
)
from app.tailoring.orchestrator import tailor_for_job

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

# One tailoring at a time: a double click must not make two resumes, and the Groq pacing is per call.
_tailor_lock = threading.Lock()

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
S = ApplicationStatus

# Statuses a person may set by hand. auto_applied is system-only, and
# applied_confirmed goes through mark-applied so it always carries a resume.
MANUAL_TARGETS = {S.matched, S.tailored, S.awaiting_user_review, S.manual_needed, S.skipped, S.rejected}


# ---------------------------------------------------------------- helpers

def _jobs_query(db: Session):
    resume_job = aliased(JobPosting)
    return (
        db.query(JobPosting, Application, ResumeVersion, resume_job.company)
        .outerjoin(Application, Application.job_posting_id == JobPosting.id)
        .outerjoin(ResumeVersion, ResumeVersion.id == Application.resume_version_id)
        .outerjoin(resume_job, resume_job.id == ResumeVersion.job_posting_id)
    )


def _get_application(db: Session, app_id: str) -> Application:
    app_row = db.get(Application, app_id)
    if not app_row:
        raise HTTPException(404, "Application not found")
    return app_row


def _get_resume(db: Session, resume_id: str) -> ResumeVersion:
    rv = db.get(ResumeVersion, resume_id)
    if not rv:
        raise HTTPException(404, "Resume not found")
    return rv


def _ensure_application(db: Session, job: JobPosting) -> Application:
    app_row = (
        db.query(Application).filter_by(job_posting_id=job.id).order_by(Application.created_at.desc()).first()
    )
    if not app_row:
        app_row = Application(job_posting_id=job.id, status=S.matched)
        db.add(app_row)
        db.commit()
        db.refresh(app_row)
    return app_row


def _application_payload(db: Session, app_row: Application) -> dict:
    row = _jobs_query(db).filter(Application.id == app_row.id).first()
    return ser.job_row(*row)


def _events_for(db: Session, app_row: Application | None) -> list[ApplicationEvent]:
    if app_row is None:
        return []
    return db.query(ApplicationEvent).filter_by(application_id=app_row.id).order_by(ApplicationEvent.id).all()


def _check_notes(notes: str | None) -> str | None:
    if notes is not None and len(notes) > 5000:
        raise HTTPException(422, "Notes are limited to 5000 characters")
    return notes.strip() or None if notes is not None else None


# ---------------------------------------------------------------- stats

@router.get("/stats")
def stats(db: Session = Depends(get_db)):
    by_status = {s.value: 0 for s in S}
    for status, n in db.query(Application.status, func.count()).group_by(Application.status):
        by_status[status.value] = n
    by_source = {
        src.value: n for src, n in db.query(JobPosting.source, func.count()).group_by(JobPosting.source)
    }
    seen = db.query(func.count(JobPosting.id)).scalar() or 0
    tailored = db.query(func.count(Application.id)).filter(Application.resume_version_id.isnot(None)).scalar() or 0
    applied = by_status["auto_applied"] + by_status["applied_confirmed"] + by_status["rejected"]

    since = utcnow() - timedelta(days=30)
    per_day: dict[str, int] = {}
    for (applied_at,) in db.query(Application.applied_at).filter(Application.applied_at >= since):
        key = applied_at.date().isoformat()
        per_day[key] = per_day.get(key, 0) + 1

    return {
        "by_status": by_status,
        "by_source": by_source,
        "needs_action": by_status["awaiting_user_review"] + by_status["manual_needed"],
        "funnel": {
            "seen": seen,
            "passed": seen - by_status["skipped"],
            "tailored": tailored,
            "applied": applied,
        },
        "resumes": db.query(func.count(ResumeVersion.id)).scalar() or 0,
        "applied_per_day": per_day,
        "last_pull_at": ser.iso(db.query(func.max(JobPosting.fetched_at)).scalar()),
        "thresholds": ser.thresholds(),
    }


# ---------------------------------------------------------------- jobs

SORTS = {
    "score": JobPosting.match_score,
    "fetched": JobPosting.fetched_at,
    "applied": Application.applied_at,
    "company": func.lower(JobPosting.company),
    "title": func.lower(JobPosting.title),
    "status": Application.status,
}


@router.get("/jobs")
def list_jobs(
    view: str = Query("all", pattern="^(all|needs_action|applied)$"),
    status: str | None = Query(None, description="comma-separated statuses"),
    source: str | None = None,
    q: str | None = Query(None, max_length=200),
    min_score: float | None = Query(None, ge=0, le=1),
    remote: bool | None = None,
    sort: str = Query("fetched", pattern="^(score|fetched|applied|company|title|status)$"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    db: Session = Depends(get_db),
):
    query = _jobs_query(db)

    if view == "needs_action":
        query = query.filter(Application.status.in_(ser.NEEDS_ACTION_STATUSES))
    elif view == "applied":
        query = query.filter(Application.status.in_(ser.APPLIED_VIEW_STATUSES))

    if status:
        try:
            wanted = [S(v) for v in status.split(",") if v]
        except ValueError:
            raise HTTPException(422, "Unknown status")
        query = query.filter(Application.status.in_(wanted))
    if source:
        try:
            query = query.filter(JobPosting.source == SourcePlatform(source))
        except ValueError:
            raise HTTPException(422, "Unknown source")
    if q:
        query = query.filter(JobPosting.title.icontains(q, autoescape=True) | JobPosting.company.icontains(q, autoescape=True))
    if min_score is not None:
        query = query.filter(JobPosting.match_score >= min_score)
    if remote is not None:
        query = query.filter(JobPosting.remote.is_(remote))

    total = query.with_entities(func.count(JobPosting.id)).order_by(None).scalar() or 0

    column = SORTS[sort]
    ordered = column.desc() if order == "desc" else column.asc()
    rows = (
        query.order_by(ordered.nulls_last(), JobPosting.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {
        "items": [ser.job_row(*r) for r in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/jobs/{job_id}")
def job_detail(job_id: str, db: Session = Depends(get_db)):
    job = db.get(JobPosting, job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    _ensure_application(db, job)
    row = _jobs_query(db).filter(JobPosting.id == job_id).first()
    breakdown = job.match_breakdown or {}
    versions = (
        db.query(ResumeVersion).filter_by(job_posting_id=job_id).order_by(ResumeVersion.created_at.desc()).all()
    )
    return {
        **ser.job_row(*row),
        "jd_text": ser.clean_jd_text(job.jd_raw_text),
        "apply_type": job.apply_type.value,
        "skill_match_ratio": breakdown.get("skill_match_ratio"),
        "experience_score": breakdown.get("experience_score"),
        "experience_required_years": breakdown.get("experience_required_years"),
        "missing_skills": breakdown.get("missing_skills", []),
        "resume_versions": [ser.resume_summary(v, job.company) for v in versions],
        "events": [ser.event_summary(e) for e in _events_for(db, row[1])],
        "thresholds": ser.thresholds(),
    }


@router.post("/jobs/{job_id}/resumes", status_code=201)
async def upload_resume(
    job_id: str,
    file: UploadFile = File(...),
    label: str | None = Form(None),
    attach: bool = Form(True),
    db: Session = Depends(get_db),
):
    """Upload a PDF you made yourself as a resume for this job, optionally attaching it to the application."""
    job = db.get(JobPosting, job_id)
    if not job:
        raise HTTPException(404, "Job not found")

    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "PDF is larger than 5 MB")
    if not data.startswith(b"%PDF-"):
        raise HTTPException(422, "That file is not a PDF")

    ser.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    path = ser.UPLOAD_DIR / f"upload_{uuid.uuid4().hex[:12]}.pdf"
    path.write_bytes(data)

    fallback = (file.filename or "Uploaded resume").rsplit(".", 1)[0]
    rv = ResumeVersion(
        job_posting_id=job_id,
        pdf_path=str(path),
        origin="uploaded",
        label=((label or "").strip() or fallback)[:120],
    )
    db.add(rv)
    db.commit()
    db.refresh(rv)

    if attach:
        app_row = _ensure_application(db, job)
        app_row.resume_version_id = rv.id
        db.commit()
    return ser.resume_summary(rv, job.company)


# ---------------------------------------------------------------- applications

class ApplicationPatch(BaseModel):
    resume_version_id: str | None = None
    notes: str | None = None
    applied_at: datetime | None = None


@router.patch("/applications/{app_id}")
def patch_application(app_id: str, body: ApplicationPatch, db: Session = Depends(get_db)):
    app_row = _get_application(db, app_id)
    sent = body.model_fields_set

    if "resume_version_id" in sent:
        if body.resume_version_id is None:
            raise HTTPException(422, "Pick a resume; use another one to replace it")
        _get_resume(db, body.resume_version_id)
        app_row.resume_version_id = body.resume_version_id
    if "notes" in sent:
        app_row.notes = _check_notes(body.notes)
    if "applied_at" in sent:
        if app_row.status not in ser.APPLIED_STATUSES:
            raise HTTPException(409, "Only applied jobs have an applied date")
        if body.applied_at is None:
            raise HTTPException(422, "Applied date cannot be empty")
        app_row.applied_at = ser.to_naive_utc(body.applied_at)
    db.commit()
    return _application_payload(db, app_row)


class MarkApplied(BaseModel):
    resume_version_id: str | None = None
    applied_at: datetime | None = None
    notes: str | None = None


@router.post("/applications/{app_id}/mark-applied")
def mark_applied(app_id: str, body: MarkApplied, db: Session = Depends(get_db)):
    app_row = _get_application(db, app_id)
    if app_row.status in ser.APPLIED_STATUSES:
        raise HTTPException(409, "Already marked as applied. Edit the resume or date instead.")

    resume_id = body.resume_version_id or app_row.resume_version_id
    if not resume_id:
        raise HTTPException(422, "Choose or upload the resume you used")
    _get_resume(db, resume_id)

    app_row.status = S.applied_confirmed
    app_row.resume_version_id = resume_id
    app_row.applied_at = ser.to_naive_utc(body.applied_at) or utcnow()
    app_row.status_detail = "Marked as applied from the dashboard"
    if body.notes is not None:
        app_row.notes = _check_notes(body.notes)
    db.commit()
    return _application_payload(db, app_row)


class StatusChange(BaseModel):
    status: S


@router.post("/applications/{app_id}/status")
def change_status(app_id: str, body: StatusChange, db: Session = Depends(get_db)):
    app_row = _get_application(db, app_id)
    target = body.status

    if target not in MANUAL_TARGETS:
        raise HTTPException(422, "Use Mark as applied to record an application")
    if app_row.status == S.auto_applied and target != S.rejected:
        raise HTTPException(409, "The pipeline already submitted this application")
    if target == S.tailored and not app_row.resume_version_id:
        raise HTTPException(409, "No resume is attached yet, so it can't be queued to apply")

    if app_row.status in ser.APPLIED_STATUSES and target not in (*ser.APPLIED_STATUSES, S.rejected):
        app_row.applied_at = None  # undoing "applied"
    app_row.status = target
    app_row.status_detail = f"Set to {target.value} from the dashboard"
    db.commit()
    return _application_payload(db, app_row)


@router.get("/applications/export.csv")
def export_applications(db: Session = Depends(get_db)):
    rows = (
        _jobs_query(db)
        .filter(Application.status.in_(ser.APPLIED_VIEW_STATUSES))
        .order_by(Application.applied_at.desc().nulls_last())
        .all()
    )

    def safe(value) -> str:
        # Titles come from the open web; stop spreadsheet apps treating them as formulas.
        text = "" if value is None else str(value)
        return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["company", "title", "source", "status", "applied_at", "resume", "resume_origin", "apply_url", "notes"])
    for r in rows:
        d = ser.job_row(*r)
        resume = d["resume"] or {}
        writer.writerow([safe(x) for x in (
            d["company"], d["title"], d["source"], d["status"], d["applied_at"],
            resume.get("name"), resume.get("origin"), d["apply_url"], d["notes"],
        )])
    return Response(
        out.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="applications.csv"'},
    )


# ---------------------------------------------------------------- pulls

BUCKETS = ("selected", "over_cap", "below")


@router.get("/pulls")
def list_pulls(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), db: Session = Depends(get_db)):
    """Pipeline runs, newest first, with how many in-field jobs each one found."""
    total = db.query(func.count(PullRun.id)).scalar() or 0
    runs = db.query(PullRun).order_by(PullRun.started_at.desc()).offset((page - 1) * page_size).limit(page_size).all()
    counts: dict[str, dict[str, int]] = {r.id: {b: 0 for b in BUCKETS} for r in runs}
    for run_id, bucket, n in (
        db.query(PullRunJob.run_id, PullRunJob.bucket, func.count())
        .filter(PullRunJob.run_id.in_(counts))
        .group_by(PullRunJob.run_id, PullRunJob.bucket)
    ):
        counts[run_id][bucket] = n
    return {
        "items": [ser.pull_run(r, counts[r.id]) for r in runs],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/pulls/{run_id}")
def pull_detail(run_id: str, db: Session = Depends(get_db)):
    run = db.get(PullRun, run_id)
    if not run:
        raise HTTPException(404, "Pull not found")
    rows = (
        db.query(PullRunJob, Application.status)
        .outerjoin(Application, Application.job_posting_id == PullRunJob.job_posting_id)
        .filter(PullRunJob.run_id == run_id)
        .order_by(PullRunJob.match_score.desc().nulls_last(), PullRunJob.company)
        .all()
    )
    counts = {b: 0 for b in BUCKETS}
    for row, _ in rows:
        counts[row.bucket] = counts.get(row.bucket, 0) + 1
    return {**ser.pull_run(run, counts), "jobs": [ser.pull_job(row, status) for row, status in rows]}


@router.post("/pulls/jobs/{pull_job_id}/tailor")
def tailor_pull_job(pull_job_id: str, db: Session = Depends(get_db)):
    """
    Make a tailored resume for one job of a pull. A job that was over the cap is saved first
    (from the snapshot taken at pull time); one that is already saved is just tailored.
    Asking again returns the resume that exists instead of spending Groq tokens twice.
    """
    row = db.get(PullRunJob, pull_job_id)
    if not row:
        raise HTTPException(404, "Pull job not found")

    with _tailor_lock:
        posting = db.get(JobPosting, row.job_posting_id) if row.job_posting_id else None
        if posting is None:
            snap = row.snapshot
            if not snap:
                raise HTTPException(409, "This job can't be tailored from here. Only jobs that passed every filter "
                                         "can, and only while the pull is recent. Apply from the posting instead.")
            posting, outcome = upsert_job(db, {
                "source": SourcePlatform(row.source),
                "source_job_id": snap["source_job_id"],
                "apply_url": row.apply_url,
                "apply_type": ApplyType(snap["apply_type"]),
                "title": row.title,
                "company": row.company,
                "location": row.location,
                "remote": row.remote,
                "jd_raw_text": snap["jd_raw_text"],
                "posted_at": row.posted_at,
                "match_score": row.match_score,
                "match_breakdown": snap["match_breakdown"],
                "passes": True,
            })
            if posting is None:
                raise HTTPException(422, "This job has no id from its source, so it can't be saved")
            row.job_posting_id = posting.id
            db.commit()

        existing = (
            db.query(ResumeVersion)
            .filter(ResumeVersion.job_posting_id == posting.id, ResumeVersion.origin == "tailored")
            .order_by(ResumeVersion.created_at.desc())
            .first()
        )
        if existing:
            return {"job_id": posting.id, "resume_id": existing.id, "created": False}
        try:
            version = tailor_for_job(db, posting)
        except Exception as e:
            logger.exception(f"Tailoring failed for job {posting.id}")
            db.rollback()
            raise HTTPException(500, f"Tailoring failed: {e}")
        if version is None:
            raise HTTPException(409, "This job scores below your tailoring threshold, so no resume was made")
        return {"job_id": posting.id, "resume_id": version.id, "created": True}


# ---------------------------------------------------------------- resumes

@router.get("/resumes")
def list_resumes(
    job_id: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    db: Session = Depends(get_db),
):
    resume_job = aliased(JobPosting)
    query = db.query(ResumeVersion, resume_job.company, resume_job.title).outerjoin(
        resume_job, resume_job.id == ResumeVersion.job_posting_id
    )
    if job_id:
        query = query.filter(ResumeVersion.job_posting_id == job_id)
    total = query.with_entities(func.count(ResumeVersion.id)).scalar() or 0
    rows = query.order_by(ResumeVersion.created_at.desc()).offset((page - 1) * page_size).limit(page_size).all()

    use_counts = dict(
        db.query(Application.resume_version_id, func.count())
        .filter(Application.resume_version_id.in_([rv.id for rv, _, _ in rows]))
        .group_by(Application.resume_version_id)
        .all()
    )
    return {
        "items": [
            {**ser.resume_summary(rv, company), "job_company": company, "job_title": title,
             "used_by_count": use_counts.get(rv.id, 0)}
            for rv, company, title in rows
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/resumes/{resume_id}")
def resume_detail(resume_id: str, db: Session = Depends(get_db)):
    rv = _get_resume(db, resume_id)
    job = db.get(JobPosting, rv.job_posting_id)
    index = ser.bullet_index()
    rewritten = rv.rewritten_content or {}

    bullets = []
    for bullet_id in rv.selected_bullet_ids or []:
        info = index.get(bullet_id)
        text = rewritten.get(bullet_id) or (info or {}).get("original", "")
        bullets.append({
            "id": bullet_id,
            "entry": (info or {}).get("entry"),
            "text": text,
            "original": (info or {}).get("original") if info and info["original"] != text else None,
        })

    used = (
        db.query(Application, JobPosting)
        .join(JobPosting, JobPosting.id == Application.job_posting_id)
        .filter(Application.resume_version_id == rv.id)
        .all()
    )
    return {
        **ser.resume_summary(rv, job.company if job else None),
        "job_company": job.company if job else None,
        "job_title": job.title if job else None,
        "bullets": bullets,
        "used_by": [
            {"job_id": j.id, "title": j.title, "company": j.company, "status": a.status.value,
             "applied_at": ser.iso(a.applied_at)}
            for a, j in used
        ],
    }


@router.get("/resumes/{resume_id}/pdf")
def resume_pdf(resume_id: str, db: Session = Depends(get_db)):
    rv = _get_resume(db, resume_id)
    path = ser.resolve_pdf(rv)
    if not path:
        raise HTTPException(404, "The PDF file for this resume is missing on disk")
    return FileResponse(path, media_type="application/pdf", filename=f"resume_{rv.id[:8]}.pdf",
                        content_disposition_type="inline")
