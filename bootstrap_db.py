"""
Run this to create / bring up to date all tables in your Postgres DB.

This is the simplest path for a solo project: Base.metadata.create_all() creates
missing tables, and the small idempotent upgrade step below adds columns that
were introduced after a table already existed (create_all never alters existing
tables). Safe to re-run any time.

Usage:
    python bootstrap_db.py
"""
import logging

from sqlalchemy import inspect, text

from app.core.db import Base, engine, SessionLocal
from app.ingestion.dedup import make_dedup_key
from app.models import job  # noqa - registers models on Base.metadata
from app.models.job import JobPosting

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def _upgrade_existing_tables() -> None:
    """Add job_postings.dedup_key (+ index) to DBs created before cross-source dedup existed."""
    columns = {c["name"] for c in inspect(engine).get_columns("job_postings")}
    if "dedup_key" not in columns:
        logger.info("Adding job_postings.dedup_key")
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE job_postings ADD COLUMN dedup_key VARCHAR"))
    with engine.begin() as conn:
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_job_postings_dedup_key ON job_postings (dedup_key)"))

    db = SessionLocal()
    try:
        missing = db.query(JobPosting).filter(JobPosting.dedup_key.is_(None)).all()
        for posting in missing:
            posting.dedup_key = make_dedup_key(posting.company, posting.title)
        db.commit()
        if missing:
            logger.info(f"Backfilled dedup_key on {len(missing)} existing jobs")
    finally:
        db.close()


def main():
    logger.info(f"Connecting to: {engine.url}")
    Base.metadata.create_all(bind=engine)
    _upgrade_existing_tables()
    logger.info("Tables created / up to date. Done.")


if __name__ == "__main__":
    main()
