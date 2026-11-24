"""The Pulls page: every in-field job of a run is kept for manual review, capped or not."""
import pytest
from fastapi.testclient import TestClient

from app.api.main import app
from app.core.db import get_db
from app.ingestion import orchestrator, url_resolver
from app.ingestion.persistence import persist_pipeline_results, record_pull_run
from app.models.job import PullRun, PullRunJob
from tests.conftest import make_job

JD = "Requirements:\n- Python, FastAPI, PostgreSQL, Docker, Redis, Celery"


def _run(monkeypatch, jobs, **kwargs):
    monkeypatch.setattr(orchestrator, "SOURCES", (("adzuna", lambda: jobs),))
    monkeypatch.setattr(url_resolver, "upgrade_job_if_possible", lambda j: j)
    listing: list = []
    scored, stats = orchestrator.run_pipeline(listing=listing, **kwargs)
    return scored, stats, listing


def test_listing_keeps_over_cap_jobs_and_drops_out_of_field_ones(monkeypatch):
    jobs = [make_job(source_job_id=str(i), company=f"Co{i}", jd_raw_text=JD) for i in range(4)]
    jobs.append(make_job(source_job_id="sr", company="Big", title="Senior Python Developer", jd_raw_text=JD))
    jobs.append(make_job(source_job_id="fe", company="Web", title="Frontend Developer", jd_raw_text=JD))
    scored, stats, listing = _run(monkeypatch, jobs, limit=2)

    assert len(listing) == 4 and stats["in_field"] == 4  # senior + frontend never reach the page
    assert [e["bucket"] for e in listing].count("selected") == 2
    assert [e["bucket"] for e in listing].count("over_cap") == 2
    # Only the capped jobs are saved for tailoring; the listing is the only record of the rest.
    assert sum(j["passes"] for j in scored) == 2
    assert all(e["note"] for e in listing if e["bucket"] == "over_cap")


def test_listing_marks_under_threshold_jobs_and_skips_the_listing_when_not_asked(monkeypatch):
    weak = make_job(source_job_id="weak", company="Weak", jd_raw_text="We use python sometimes.")
    strong = make_job(source_job_id="ok", company="Strong", jd_raw_text=JD)
    _, _, listing = _run(monkeypatch, [weak, strong])
    assert {e["source_job_id"]: e["bucket"] for e in listing} == {"ok": "selected", "weak": "below"}
    assert next(e for e in listing if e["bucket"] == "below")["note"]

    monkeypatch.setattr(orchestrator, "SOURCES", (("adzuna", lambda: [strong]),))
    assert orchestrator.run_pipeline()[0]  # listing is optional


def test_listing_shows_target_titles_and_only_strong_generic_ones(monkeypatch):
    weak_jd = "We use python sometimes."
    jobs = [
        make_job(source_job_id="t-weak", company="A", title="Machine Learning Engineer", jd_raw_text=weak_jd),
        make_job(source_job_id="g-weak", company="B", title="Full-Stack Engineer", jd_raw_text=weak_jd),
        make_job(source_job_id="g-strong", company="C", title="Software Engineer", jd_raw_text=JD),
        make_job(source_job_id="annot", company="D", title="AI Content Reviewer Video Annotation", jd_raw_text=JD),
    ]
    _, stats, listing = _run(monkeypatch, jobs)
    assert {e["source_job_id"]: e["bucket"] for e in listing} == {"t-weak": "below", "g-strong": "selected"}
    assert stats["in_field"] == 2


@pytest.fixture
def client(db):
    app.dependency_overrides[get_db] = lambda: db
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_pulls_api_lists_runs_and_links_saved_jobs(monkeypatch, db, client):
    jobs = [make_job(source_job_id=str(i), company=f"Co{i}", jd_raw_text=JD) for i in range(3)]
    scored, stats, listing = _run(monkeypatch, jobs, limit=1)
    persist_pipeline_results(db, scored)
    run = record_pull_run(db, stats, listing)

    runs = client.get("/api/pulls").json()
    assert runs["total"] == 1
    assert runs["items"][0]["counts"] == {"selected": 1, "over_cap": 2, "below": 0}
    assert runs["items"][0]["pulled"] == 3

    detail = client.get(f"/api/pulls/{run.id}").json()
    assert detail["total"] == 3
    assert detail["per_source"] == {"adzuna": 3}   # the page shows what each source returned
    by_bucket = {}
    for j in detail["jobs"]:
        by_bucket.setdefault(j["bucket"], []).append(j)
    picked = by_bucket["selected"][0]
    assert picked["job_id"] and picked["status"] == "matched"      # saved, so it has a drawer
    assert all(j["job_id"] is None for j in by_bucket["over_cap"])  # review-only, never saved
    assert all(j["apply_url"] and j["status"] is None for j in by_bucket["over_cap"])


def test_pulls_api_404_and_newest_first(db, client):
    assert client.get("/api/pulls/nope").status_code == 404
    assert client.get("/api/pulls").json() == {"items": [], "total": 0, "page": 1, "page_size": 20}

    for minute in (1, 2):
        from datetime import datetime
        run = PullRun(started_at=datetime(2026, 11, 14, 10, minute), stats={"pulled": minute})
        run.jobs.append(PullRunJob(bucket="selected", source="adzuna", title="t", company="c", apply_url="https://x.test/1"))
        db.add(run)
    db.commit()
    assert [r["pulled"] for r in client.get("/api/pulls").json()["items"]] == [2, 1]


def test_over_cap_rows_keep_a_snapshot_and_old_ones_are_cleared(monkeypatch, db):
    from datetime import timedelta
    from app.core.clock import utcnow

    jobs = [make_job(source_job_id=str(i), company=f"Co{i}", jd_raw_text=JD) for i in range(3)]
    scored, stats, listing = _run(monkeypatch, jobs, limit=1)
    old = record_pull_run(db, stats, listing)
    rows = {r.bucket: r for r in old.jobs}
    assert rows["selected"].snapshot is None
    snap = next(r for r in old.jobs if r.bucket == "over_cap").snapshot
    assert snap["jd_raw_text"] == JD and snap["apply_type"] == "link_only" and snap["source_job_id"]
    assert snap["match_breakdown"]["matched_skills"]

    old.started_at = utcnow() - timedelta(days=30)
    db.commit()
    record_pull_run(db, stats, listing)  # the next run prunes snapshots of runs past MAX_JOB_AGE_DAYS
    db.refresh(old)
    assert all(r.snapshot is None for r in old.jobs)
    assert any(r.snapshot for r in db.query(PullRunJob).filter(PullRunJob.run_id != old.id))
