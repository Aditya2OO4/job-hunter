"""
Core DB models.

JobPosting   - one row per unique job pulled from any source
ResumeVersion - one row per tailored resume generated for a specific JobPosting
Application  - one row per application attempt, tracks status + outcome
"""
import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    String, Text, Float, DateTime, ForeignKey, Enum, JSON, UniqueConstraint
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


def gen_uuid() -> str:
    return str(uuid.uuid4())


class SourcePlatform(str, enum.Enum):
    greenhouse = "greenhouse"
    lever = "lever"
    ashby = "ashby"
    adzuna = "adzuna"
    remoteok = "remoteok"
    jooble = "jooble"
    workable = "workable"
    linkedin = "linkedin"
    naukri = "naukri"
    remotive = "remotive"
    himalayas = "himalayas"
    jobicy = "jobicy"
    weworkremotely = "weworkremotely"
    other = "other"


class ApplyType(str, enum.Enum):
    api_submit = "api_submit"          # we can POST the application directly
    autofill_review = "autofill_review"  # we fill the form, human clicks submit
    link_only = "link_only"            # no automation possible, just notify with link


class ApplicationStatus(str, enum.Enum):
    matched = "matched"                # scored, not yet tailored
    tailored = "tailored"              # resume generated, not yet applied
    auto_applied = "auto_applied"      # submitted programmatically
    awaiting_user_review = "awaiting_user_review"  # autofilled, waiting on human click
    manual_needed = "manual_needed"    # could not automate at all, link sent
    applied_confirmed = "applied_confirmed"  # user confirmed manual submission
    rejected = "rejected"
    skipped = "skipped"                # below threshold or excluded


class JobPosting(Base):
    __tablename__ = "job_postings"
    __table_args__ = (UniqueConstraint("source", "source_job_id", name="uq_source_job"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=gen_uuid)

    source: Mapped[SourcePlatform] = mapped_column(Enum(SourcePlatform), nullable=False)
    source_job_id: Mapped[str] = mapped_column(String, nullable=False)  # platform's own job id
    apply_url: Mapped[str] = mapped_column(String, nullable=False)
    apply_type: Mapped[ApplyType] = mapped_column(Enum(ApplyType), default=ApplyType.link_only)

    title: Mapped[str] = mapped_column(String, nullable=False)
    company: Mapped[str] = mapped_column(String, nullable=False)
    location: Mapped[str] = mapped_column(String, nullable=True)
    remote: Mapped[bool] = mapped_column(default=False)

    jd_raw_text: Mapped[str] = mapped_column(Text, nullable=False)
    jd_skills_extracted: Mapped[dict] = mapped_column(JSON, default=dict)  # extracted skill taxonomy hits

    # Normalized company|title, shared by the same role seen via different sources
    # (see app/ingestion/dedup.py). Indexed so cross-source lookups stay cheap.
    dedup_key: Mapped[str] = mapped_column(String, nullable=True, index=True)

    posted_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    match_score: Mapped[float] = mapped_column(Float, nullable=True)  # 0-1, JD-vs-resume similarity
    match_breakdown: Mapped[dict] = mapped_column(JSON, default=dict)  # per-skill match detail

    applications: Mapped[list["Application"]] = relationship(back_populates="job_posting")


class ResumeVersion(Base):
    __tablename__ = "resume_versions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=gen_uuid)
    job_posting_id: Mapped[str] = mapped_column(String, ForeignKey("job_postings.id"), nullable=False)

    selected_bullet_ids: Mapped[list] = mapped_column(JSON, default=list)  # bullet ids pulled from resume_master.json
    rewritten_content: Mapped[dict] = mapped_column(JSON, default=dict)   # LLM-rewritten section text
    pdf_path: Mapped[str] = mapped_column(String, nullable=True)          # path to generated tailored PDF
    origin: Mapped[str] = mapped_column(String, nullable=True, default="tailored")  # "tailored" | "uploaded"
    label: Mapped[str] = mapped_column(String, nullable=True)             # human name, set for uploaded resumes

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Application(Base):
    __tablename__ = "applications"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=gen_uuid)
    job_posting_id: Mapped[str] = mapped_column(String, ForeignKey("job_postings.id"), nullable=False)
    resume_version_id: Mapped[str] = mapped_column(String, ForeignKey("resume_versions.id"), nullable=True)

    status: Mapped[ApplicationStatus] = mapped_column(Enum(ApplicationStatus), default=ApplicationStatus.matched)
    status_detail: Mapped[str] = mapped_column(Text, nullable=True)  # error msg / reason (system-written)
    notes: Mapped[str] = mapped_column(Text, nullable=True)          # free-text notes (user-written, from the dashboard)

    notified_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    applied_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    job_posting: Mapped["JobPosting"] = relationship(back_populates="applications")
