import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# Must be set before app modules import settings / create the engine.
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["RESUME_MASTER_PATH"] = os.path.join(ROOT, "resume_master.json")
os.environ["SMTP_USERNAME"] = ""
os.environ["NOTIFY_EMAIL_TO"] = "me@example.com"
os.environ["DASHBOARD_ALLOWED_HOSTS"] = "testserver,localhost,127.0.0.1"

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base
from app.models import job  # noqa


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def make_job(**overrides):
    from app.models.job import SourcePlatform, ApplyType
    base = {
        "source": SourcePlatform.adzuna,
        "source_job_id": "1",
        "apply_url": "https://example.com/apply/1",
        "apply_type": ApplyType.link_only,
        "title": "Python Developer",
        "company": "Acme Pvt Ltd",
        "location": "Pune",
        "remote": False,
        "jd_raw_text": "python fastapi",
        "match_score": 0.8,
        "match_breakdown": {"matched_skills": ["python"], "passes_threshold": True},
        "passes": True,
        "skip_reason": None,
    }
    base.update(overrides)
    return base
