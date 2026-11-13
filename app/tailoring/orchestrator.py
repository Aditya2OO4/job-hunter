"""
Tailoring orchestrator: given a JobPosting that passed the 50% threshold,
produces a complete ResumeVersion (selected bullets + rewritten text + PDF)
and persists it - this IS the permanent record Aditya can look back on later
to know exactly which resume content was used for which application.
"""
import logging

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.job import JobPosting, ResumeVersion, Application, ApplicationStatus
from app.tailoring.bullet_selector import _bullet_relevance, _norm, select_bullets_for_job
from app.tailoring.llm_rewriter import rewrite_bullets
from app.tailoring.pdf_generator import generate_resume_pdf

logger = logging.getLogger(__name__)


def tailor_for_job(db: Session, job: JobPosting) -> ResumeVersion | None:
    threshold = settings.min_match_score_to_tailor
    if job.match_score is None or job.match_score < threshold:
        logger.info(f"Skipping tailoring for {job.id} - below {threshold:.0%} threshold ({job.match_score})")
        return None

    matched_skills = (job.match_breakdown or {}).get("matched_skills", [])
    selected_sections = select_bullets_for_job(matched_skills)

    # Flatten all selected bullets across sections for the rewrite call
    all_bullets = []
    for section in selected_sections.values():
        for entry in section:
            all_bullets.extend(entry["bullets"])

    # Only the bullets most relevant to this JD go to the LLM (the whole resume is ~21 bullets,
    # ~4k tokens a call); the rest keep the candidate's own wording. Ties keep resume order.
    jd_skills = {_norm(s) for s in matched_skills}
    ranked = sorted(all_bullets, key=lambda b: _bullet_relevance(b, jd_skills), reverse=True)
    rewritten_map = {b["id"]: b["text"] for b in all_bullets}
    rewritten_map.update(rewrite_bullets(ranked[: settings.llm_max_bullets], job.jd_raw_text))

    pdf_path = generate_resume_pdf(selected_sections, rewritten_map)

    selected_bullet_ids = [b["id"] for b in all_bullets]

    resume_version = ResumeVersion(
        job_posting_id=job.id,
        selected_bullet_ids=selected_bullet_ids,
        rewritten_content=rewritten_map,
        pdf_path=pdf_path,
        origin="tailored",
    )
    db.add(resume_version)
    db.commit()
    db.refresh(resume_version)

    # Update (or create) the Application row to reflect "tailored" status,
    # linking it permanently to this exact ResumeVersion.
    app_row = (
        db.query(Application)
        .filter_by(job_posting_id=job.id)
        .order_by(Application.created_at.desc())
        .first()
    )
    if app_row:
        app_row.resume_version_id = resume_version.id
        app_row.status = ApplicationStatus.tailored
    else:
        app_row = Application(
            job_posting_id=job.id,
            resume_version_id=resume_version.id,
            status=ApplicationStatus.tailored,
        )
        db.add(app_row)
    db.commit()

    logger.info(f"Tailored resume generated for job {job.id} -> {pdf_path}")
    return resume_version
