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
from app.models.job import Application, ApplicationEvent, JobPosting, SourcePlatform

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# (table, column, SQL type) - columns added after a table already existed.
# Base.metadata.create_all() never alters existing tables, so add them here.
_ADDED_COLUMNS = [
    ("job_postings", "dedup_key", "VARCHAR"),
    ("applications", "notes", "TEXT"),
    ("resume_versions", "origin", "VARCHAR"),
    ("resume_versions", "label", "VARCHAR"),
    ("pull_run_jobs", "snapshot", "JSON"),
]


def _add_missing_enum_values() -> None:
    """Postgres enums don't grow on their own: add any SourcePlatform members the DB type lacks."""
    if engine.dialect.name != "postgresql":
        return
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        existing = {
            row[0]
            for row in conn.execute(
                text("SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid WHERE t.typname = 'sourceplatform'")
            )
        }
        for member in SourcePlatform:
            if existing and member.name not in existing:
                logger.info(f"Adding source '{member.name}' to the sourceplatform enum")
                conn.execute(text(f"ALTER TYPE sourceplatform ADD VALUE IF NOT EXISTS '{member.name}'"))


def _upgrade_existing_tables() -> None:
    """Bring DBs created by older versions up to the current models. Idempotent."""
    _add_missing_enum_values()
    insp = inspect(engine)
    for table, column, sql_type in _ADDED_COLUMNS:
        if column not in {c["name"] for c in insp.get_columns(table)}:
            logger.info(f"Adding {table}.{column}")
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}"))

    with engine.begin() as conn:
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_job_postings_dedup_key ON job_postings (dedup_key)"))
        conn.execute(text("UPDATE resume_versions SET origin = 'tailored' WHERE origin IS NULL"))

    db = SessionLocal()
    try:
        missing = db.query(JobPosting).filter(JobPosting.dedup_key.is_(None)).all()
        for posting in missing:
            posting.dedup_key = make_dedup_key(posting.company, posting.title)
        db.commit()
        if missing:
            logger.info(f"Backfilled dedup_key on {len(missing)} existing jobs")
        added = _backfill_events(db)
        if added:
            logger.info(f"Gave {added} existing applications a starting timeline event")
    finally:
        db.close()


def _backfill_events(db) -> int:
    """Give applications that predate the timeline one starting event with their current status."""
    has_events = db.query(ApplicationEvent.application_id).distinct()
    bare = db.query(Application).filter(Application.id.notin_(has_events)).all()
    for app_row in bare:
        db.add(ApplicationEvent(
            application_id=app_row.id,
            kind="status",
            status=app_row.status,
            detail=app_row.status_detail or "Status when the timeline was introduced",
            created_at=app_row.updated_at or app_row.created_at,
        ))
    db.commit()
    return len(bare)


def main():
    logger.info(f"Connecting to: {engine.url}")
    Base.metadata.create_all(bind=engine)
    _upgrade_existing_tables()
    logger.info("Tables created / up to date. Done.")


if __name__ == "__main__":
    main()
