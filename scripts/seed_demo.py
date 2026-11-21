"""
Fill a throwaway SQLite database with realistic fake jobs so you can look at the
dashboard without running the pipeline.

    DATABASE_URL=sqlite:///demo.db python -m scripts.seed_demo
    DATABASE_URL=sqlite:///demo.db python run_dashboard.py

Refuses to run against anything but SQLite so it can never touch your real data.
Generated PDFs go to ./generated_resumes relative to the current directory.
"""
import random
import sys
from datetime import timedelta

from app.core.clock import utcnow
from app.core.config import settings

if not settings.database_url.startswith("sqlite"):
    sys.exit("seed_demo only runs against SQLite (set DATABASE_URL=sqlite:///demo.db)")

from app.core.db import Base, SessionLocal, engine  # noqa: E402
from app.ingestion.dedup import make_dedup_key  # noqa: E402
from app.matching.scorer import score_job  # noqa: E402
from app.models.job import (  # noqa: E402
    Application, ApplicationStatus as S, ApplyType, JobPosting, ResumeVersion, SourcePlatform as P,
)
from app.tailoring.bullet_selector import select_bullets_for_job  # noqa: E402
from app.tailoring.pdf_generator import generate_resume_pdf  # noqa: E402

random.seed(7)

ROLES = [
    ("Python Backend Developer", "FastAPI, PostgreSQL, Docker and REST APIs. 0-2 years of experience."),
    ("AI Engineer", "Build LLM applications with RAG, Python, FastAPI and vector databases. Freshers welcome."),
    ("Machine Learning Engineer Intern", "PyTorch, NLP, scikit-learn, Python. Work on text classification and BERT fine-tuning."),
    ("Generative AI Developer", "LangChain, OpenAI APIs, Python, Redis, Docker. Prompt engineering for production chatbots."),
    ("NLP Engineer", "Python, Hugging Face Transformers, spaCy, PostgreSQL. 1-2 years of experience with NLP."),
    ("Voice AI Engineer", "Real-time speech pipelines: WebSockets, FastAPI, STT/TTS providers, Python."),
    ("Data Scientist", "Python, pandas, scikit-learn, SQL. Build models and dashboards for the growth team."),
    ("Backend Engineer, Payments", "Python, FastAPI, Razorpay, PostgreSQL, Redis, Celery. 1-3 years of experience."),
    ("AI/ML Associate", "Python, machine learning, deep learning, PyTorch, Docker, Git."),
    ("Full Stack Developer", "React, Node.js, TypeScript, Python optional. 2+ years of experience."),
    ("Conversational AI Developer", "LLM agents, Python, FastAPI, Twilio, WebSockets, Groq."),
    ("Computer Vision Engineer", "OpenCV, PyTorch, Python, Docker, model deployment."),
]
COMPANIES = ["Northwind Labs", "Quillbyte", "Paperplane AI", "Zenith Robotics", "Kiln Systems", "Tessera Health",
             "Lumen Analytics", "Orchard Pay", "Voxel Works", "Fernhill", "Cobalt Mind", "Gridline", "Maple Data",
             "Sundial AI", "Harbor Stack", "Pixelmint", "Aster Cloud", "Ledgerly"]
LOCATIONS = ["Pune", "Bengaluru", "Hyderabad", "Remote", "Mumbai", "Remote (India)", "Chennai"]
SOURCES = [P.adzuna, P.adzuna, P.jooble, P.remoteok]


def main():
    Base.metadata.create_all(engine)
    db = SessionLocal()
    now = utcnow()
    made = 0
    pairs = [(r, c) for r in ROLES for c in COMPANIES]
    random.shuffle(pairs)

    statuses = (
        [S.skipped] * 14 + [S.matched] * 6 + [S.tailored] * 4 + [S.awaiting_user_review] * 4
        + [S.manual_needed] * 3 + [S.auto_applied] * 2 + [S.applied_confirmed] * 6 + [S.rejected] * 2
    )
    for i, status in enumerate(statuses):
        (title, jd), company = pairs[i]
        source = random.choice(SOURCES)
        remote_loc = random.choice(LOCATIONS)
        score = score_job(jd)
        match_score = score["score"] if status != S.skipped else round(random.uniform(0.18, 0.46), 4)
        job = JobPosting(
            source=source, source_job_id=f"demo-{i}", apply_url=f"https://example.com/jobs/{i}",
            apply_type=ApplyType.link_only, title=title, company=company, location=remote_loc,
            remote="Remote" in remote_loc, jd_raw_text=jd + " We offer a collaborative team and mentorship.",
            jd_skills_extracted={"matched_skills": score["matched_skills"]},
            dedup_key=make_dedup_key(company, title),
            fetched_at=now - timedelta(hours=random.randint(1, 24 * 9)),
            match_score=match_score, match_breakdown={**score, "score": match_score},
        )
        db.add(job)
        db.commit()

        app_row = Application(
            job_posting_id=job.id, status=status,
            status_detail="Title contains excluded keyword 'senior'" if status == S.skipped else None,
        )
        if status not in (S.skipped, S.matched):
            sections = select_bullets_for_job(score["matched_skills"])
            flat = [b for sec in sections.values() for e in sec for b in e["bullets"]]
            rewritten = {b["id"]: b["text"] for b in flat}
            rv = ResumeVersion(
                job_posting_id=job.id, selected_bullet_ids=[b["id"] for b in flat], rewritten_content=rewritten,
                pdf_path=generate_resume_pdf(sections, rewritten), origin="tailored",
                created_at=job.fetched_at + timedelta(minutes=20),
            )
            db.add(rv)
            db.commit()
            app_row.resume_version_id = rv.id
        if status in (S.auto_applied, S.applied_confirmed, S.rejected):
            app_row.applied_at = now - timedelta(days=random.randint(0, 12), hours=random.randint(0, 20))
        if status in (S.awaiting_user_review, S.manual_needed):
            app_row.notified_at = now - timedelta(hours=random.randint(1, 30))
            app_row.status_detail = (
                "Autofill filled: first name, last name, email, phone, resume. Preview screenshot saved."
                if status == S.awaiting_user_review else "No recognizable form fields found on apply page")
        if status == S.applied_confirmed and random.random() < 0.5:
            app_row.notes = "Applied through the company careers page."
        db.add(app_row)
        db.commit()
        made += 1
    print(f"Seeded {made} demo jobs into {settings.database_url}")


if __name__ == "__main__":
    main()
