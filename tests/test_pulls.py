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


# ---------------------------------------------------------------- tailor from the Pulls page

HDR = {"X-Requested-With": "job-hunter"}


@pytest.fixture
def pulled(monkeypatch, db):
    """A recorded run: 1 selected + saved, 2 over the cap (never saved). Groq and the PDF step are stubbed."""
    from app.tailoring import orchestrator as tailoring

    calls = []
    monkeypatch.setattr(tailoring, "rewrite_bullets", lambda bullets, jd: calls.append(jd) or {b["id"]: b["text"] for b in bullets})
    monkeypatch.setattr(tailoring, "generate_resume_pdf", lambda sections, mapping, **kw: "x.pdf")
    jobs = [make_job(source_job_id=str(i), company=f"Co{i}", jd_raw_text=JD) for i in range(3)]
    scored, stats, listing = _run(monkeypatch, jobs, limit=1)
    persist_pipeline_results(db, scored)
    run = record_pull_run(db, stats, listing)
    by = {}
    for r in run.jobs:
        by.setdefault(r.bucket, []).append(r)
    return run, by, calls


def test_tailoring_an_over_cap_job_saves_it_and_links_the_row(db, client, pulled):
    from app.models.job import Application, ApplicationStatus, JobPosting, ResumeVersion

    run, by, calls = pulled
    row = by["over_cap"][0]
    listed = {j["id"]: j for j in client.get(f"/api/pulls/{run.id}").json()["jobs"]}
    assert listed[row.id]["can_tailor"] is True and listed[row.id]["job_id"] is None
    assert db.query(JobPosting).count() == 1

    res = client.post(f"/api/pulls/jobs/{row.id}/tailor", headers=HDR)
    assert res.status_code == 200
    body = res.json()
    assert body["created"] is True
    posting = db.get(JobPosting, body["job_id"])
    assert posting.company == row.company and posting.jd_raw_text == JD and posting.apply_type.value == "link_only"
    assert db.get(ResumeVersion, body["resume_id"]).job_posting_id == posting.id
    assert db.query(Application).filter_by(job_posting_id=posting.id).one().status == ApplicationStatus.tailored
    db.refresh(row)
    assert row.job_posting_id == posting.id and len(calls) == 1

    listed = {j["id"]: j for j in client.get(f"/api/pulls/{run.id}").json()["jobs"]}
    assert listed[row.id]["job_id"] == posting.id and listed[row.id]["status"] == "tailored"
    assert listed[row.id]["can_tailor"] is False


def test_tailoring_twice_reuses_the_resume_and_spends_nothing(db, client, pulled):
    from app.models.job import ResumeVersion

    _, by, calls = pulled
    row = by["over_cap"][0]
    first = client.post(f"/api/pulls/jobs/{row.id}/tailor", headers=HDR).json()
    again = client.post(f"/api/pulls/jobs/{row.id}/tailor", headers=HDR).json()
    assert again == {**first, "created": False}
    assert db.query(ResumeVersion).count() == 1 and len(calls) == 1


def test_a_picked_job_still_waiting_in_matched_can_be_tailored(db, client, pulled):
    run, by, calls = pulled
    row = by["selected"][0]
    listed = {j["id"]: j for j in client.get(f"/api/pulls/{run.id}").json()["jobs"]}
    assert listed[row.id]["can_tailor"] is True and listed[row.id]["status"] == "matched"
    res = client.post(f"/api/pulls/jobs/{row.id}/tailor", headers=HDR).json()
    assert res["job_id"] == row.job_posting_id and res["created"] is True


def test_tailoring_refuses_rows_it_cannot_save(db, client, pulled):
    run, by, _ = pulled
    assert client.post("/api/pulls/jobs/nope/tailor", headers=HDR).status_code == 404

    expired = by["over_cap"][1]
    expired.snapshot = None  # cleared once the pull aged out
    db.commit()
    res = client.post(f"/api/pulls/jobs/{expired.id}/tailor", headers=HDR)
    assert res.status_code == 409 and "Apply from the posting" in res.json()["detail"]
    listed = {j["id"]: j for j in client.get(f"/api/pulls/{run.id}").json()["jobs"]}
    assert listed[expired.id]["can_tailor"] is False
    assert client.post(f"/api/pulls/jobs/{expired.id}/tailor").status_code == 403  # needs the CSRF header


def test_a_failed_tailoring_reports_it_and_keeps_the_saved_job(db, client, pulled, monkeypatch):
    from app.api import routes
    from app.models.job import JobPosting

    _, by, _ = pulled
    row = by["over_cap"][0]

    def boom(db, job):
        raise RuntimeError("pdf engine down")

    monkeypatch.setattr(routes, "tailor_for_job", boom)
    res = client.post(f"/api/pulls/jobs/{row.id}/tailor", headers=HDR)
    assert res.status_code == 500 and "pdf engine down" in res.json()["detail"]
    db.refresh(row)
    assert row.job_posting_id and db.get(JobPosting, row.job_posting_id)  # saved, so a retry just tailors it
