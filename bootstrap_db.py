"""
Run this ONCE to create all tables in your Postgres DB.

This is the simplest path to get started - it bypasses Alembic migration
history and just does Base.metadata.create_all(), which is fine for a solo
personal project. If you later change models/job.py and need to alter
existing tables without losing data, use Alembic instead (see README).

Usage:
    python bootstrap_db.py
"""
import logging

from app.core.db import Base, engine
from app.models import job  # noqa - registers models on Base.metadata

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def main():
    logger.info(f"Connecting to: {engine.url}")
    Base.metadata.create_all(bind=engine)
    logger.info("All tables created (or already existed). Done.")


if __name__ == "__main__":
    main()
