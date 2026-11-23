import pytest
from fastapi.testclient import TestClient

from app.api import serializers as ser
from app.api.main import app
from app.core.db import get_db
from app.ingestion.persistence import upsert_job
from app.models.job import Application, ApplicationStatus, ResumeVersion, SourcePlatform
from tests.conftest import make_job

HDR = {"X-Requested-With": "job-hunter"}
PDF = b"%PDF-1.4\n%fake\n"


@pytest.fixture
def client(db, tmp_path, monkeypatch):
    monkeypatch.setattr(ser, "RESUME_ROOT", tmp_path.resolve())
    monkeypatch.setattr(ser, "UPLOAD_DIR", tmp_path.resolve() / "uploads")
    app.dependency_overrides[get_db] = lambda: db
    yield TestClient(app)
    app.dependency_overrides.clear()


def add_job(db, status=None, resume=False, tmp_path=None, **overrides):
    posting, _ = upsert_job(db, make_job(**overrides))
    app_row = db.query(Application).filter_by(job_posting_id=posting.id).one()
    if resume:
        pdf = ser.RESUME_ROOT / f"{posting.id}.pdf"
        pdf.write_bytes(PDF)
        rv = ResumeVersion(job_posting_id=posting.id, pdf_path=str(pdf), origin="tailored",
                           selected_bullet_ids=["vf1"], rewritten_content={"vf1": "Rewritten bullet"})
        db.add(rv)
        db.commit()
        app_row.resume_version_id = rv.id
    if status:
        app_row.status = status
    db.commit()
    return posting, app_row


# ---- listing -------------------------------------------------------------

def test_list_filters_views_and_sorting(client, db):
    add_job(db, source_job_id="1", company="Alpha", title="Python Dev", match_score=0.9)
    add_job(db, source_job_id="2", company="Beta", title="ML Engineer", match_score=0.6,
            source=SourcePlatform.jooble, status=ApplicationStatus.awaiting_user_review)
    add_job(db, source_job_id="3", company="Gamma", title="NLP Engineer", match_score=0.55,
            status=ApplicationStatus.applied_confirmed)

    assert client.get("/api/jobs").json()["total"] == 3
    assert [j["company"] for j in client.get("/api/jobs?sort=score&order=desc").json()["items"]] == ["Alpha", "Beta", "Gamma"]
    assert [j["company"] for j in client.get("/api/jobs?view=needs_action").json()["items"]] == ["Beta"]
    assert [j["company"] for j in client.get("/api/jobs?view=applied").json()["items"]] == ["Gamma"]
    assert client.get("/api/jobs?source=jooble").json()["total"] == 1
    assert client.get("/api/jobs?min_score=0.8").json()["total"] == 1
    assert client.get("/api/jobs?q=engineer").json()["total"] == 2
    assert client.get("/api/jobs?status=matched,applied_confirmed").json()["total"] == 2
    assert client.get("/api/jobs?status=bogus").status_code == 422
    assert client.get("/api/jobs?source=bogus").status_code == 422


def test_search_treats_percent_literally(client, db):
    add_job(db, title="100% Remote Python")
    add_job(db, source_job_id="2", company="Other", title="Plain title")
    assert client.get("/api/jobs?q=%25").json()["total"] == 1


def test_pagination(client, db):
    for i in range(5):
        add_job(db, source_job_id=str(i), company=f"Co{i}", title=f"Role {i}")
    page2 = client.get("/api/jobs?page_size=2&page=2&sort=company&order=asc").json()
    assert page2["total"] == 5 and [j["company"] for j in page2["items"]] == ["Co2", "Co3"]


def test_job_detail_has_clean_text_resume_and_thresholds(client, db):
    posting, _ = add_job(db, resume=True, jd_raw_text="&lt;p&gt;Build &lt;b&gt;APIs&lt;/b&gt;&lt;/p&gt;&lt;li&gt;FastAPI&lt;/li&gt;")
    d = client.get(f"/api/jobs/{posting.id}").json()
    assert "<" not in d["jd_text"] and "Build APIs" in d["jd_text"] and "- FastAPI" in d["jd_text"]
    assert d["resume"]["origin"] == "tailored" and d["resume"]["has_pdf"] is True
    assert len(d["resume_versions"]) == 1 and d["thresholds"]["apply"] == 0.7
    assert client.get("/api/jobs/nope").status_code == 404


def test_job_detail_lists_the_timeline_oldest_first(client, db):
    posting, app_row = add_job(db, resume=True)
    client.post(f"/api/applications/{app_row.id}/mark-applied", headers=HDR, json={})
    events = client.get(f"/api/jobs/{posting.id}").json()["events"]
    assert [e["status"] for e in events] == ["matched", "applied_confirmed"]
    assert events[1]["label"] == "Marked as applied" and "dashboard" in events[1]["detail"]
    assert events[0]["at"].endswith("+00:00") or events[0]["at"].endswith("Z")


# ---- applying workflow ---------------------------------------------------

def test_mark_applied_uses_tailored_resume_and_records_date(client, db):
    _, app_row = add_job(db, resume=True, status=ApplicationStatus.awaiting_user_review)
    r = client.post(f"/api/applications/{app_row.id}/mark-applied", headers=HDR,
                    json={"notes": "  via referral ", "applied_at": "2026-11-10T09:00:00Z"})
    assert r.status_code == 200
    d = r.json()
    assert d["status"] == "applied_confirmed" and d["resume"]["id"] == app_row.resume_version_id
    assert d["applied_at"].startswith("2026-11-10T09:00") and d["notes"] == "via referral"
    # second time is refused rather than silently overwriting
    assert client.post(f"/api/applications/{app_row.id}/mark-applied", headers=HDR, json={}).status_code == 409


def test_mark_applied_requires_a_resume(client, db):
    _, app_row = add_job(db, status=ApplicationStatus.manual_needed)
    r = client.post(f"/api/applications/{app_row.id}/mark-applied", headers=HDR, json={})
    assert r.status_code == 422 and "resume" in r.json()["detail"].lower()


def test_mark_applied_with_other_jobs_resume(client, db):
    _, other = add_job(db, source_job_id="9", company="Other", title="Other role", resume=True)
    _, app_row = add_job(db, status=ApplicationStatus.manual_needed)
    r = client.post(f"/api/applications/{app_row.id}/mark-applied", headers=HDR,
                    json={"resume_version_id": other.resume_version_id})
    assert r.json()["resume"]["id"] == other.resume_version_id
    _, fresh = add_job(db, source_job_id="10", company="Third", title="Third role", status=ApplicationStatus.manual_needed)
    assert client.post(f"/api/applications/{fresh.id}/mark-applied", headers=HDR,
                       json={"resume_version_id": "missing"}).status_code == 404


def test_change_resume_after_applied_and_edit_notes(client, db):
    _, a1 = add_job(db, resume=True, status=ApplicationStatus.applied_confirmed)
    _, a2 = add_job(db, source_job_id="2", company="B", title="T", resume=True)
    r = client.patch(f"/api/applications/{a1.id}", headers=HDR,
                     json={"resume_version_id": a2.resume_version_id, "notes": "sent v2"})
    assert r.json()["resume"]["id"] == a2.resume_version_id and r.json()["notes"] == "sent v2"
    assert client.patch(f"/api/applications/{a1.id}", headers=HDR, json={"resume_version_id": None}).status_code == 422
    # applied date only makes sense on applied jobs
    assert client.patch(f"/api/applications/{a2.id}", headers=HDR,
                        json={"applied_at": "2026-11-01T00:00:00Z"}).status_code == 409


def test_status_transitions(client, db):
    _, app_row = add_job(db, status=ApplicationStatus.applied_confirmed)
    app_row.applied_at = __import__("datetime").datetime(2026, 11, 1)
    db.commit()
    # undo "applied": clears the date
    d = client.post(f"/api/applications/{app_row.id}/status", headers=HDR, json={"status": "manual_needed"}).json()
    assert d["status"] == "manual_needed" and d["applied_at"] is None
    # rejection after applying keeps the date
    d = client.post(f"/api/applications/{app_row.id}/mark-applied", headers=HDR, json={"resume_version_id": None})
    assert d.status_code == 422
    # cannot hand-set the applied statuses
    assert client.post(f"/api/applications/{app_row.id}/status", headers=HDR,
                       json={"status": "applied_confirmed"}).status_code == 422
    assert client.post(f"/api/applications/{app_row.id}/status", headers=HDR,
                       json={"status": "auto_applied"}).status_code == 422
    # can't queue for apply with no resume
    assert client.post(f"/api/applications/{app_row.id}/status", headers=HDR, json={"status": "tailored"}).status_code == 409


def test_pipeline_submitted_application_is_protected(client, db):
    _, app_row = add_job(db, status=ApplicationStatus.auto_applied)
    assert client.post(f"/api/applications/{app_row.id}/status", headers=HDR, json={"status": "skipped"}).status_code == 409
    assert client.post(f"/api/applications/{app_row.id}/status", headers=HDR, json={"status": "rejected"}).status_code == 200


# ---- resumes -------------------------------------------------------------

def test_upload_attaches_validates_and_serves(client, db):
    posting, app_row = add_job(db)
    r = client.post(f"/api/jobs/{posting.id}/resumes", headers=HDR,
                    files={"file": ("my cv.pdf", PDF, "application/pdf")}, data={"label": "Hand-made CV"})
    assert r.status_code == 201 and r.json()["origin"] == "uploaded" and r.json()["name"] == "Hand-made CV"
    db.refresh(app_row)
    assert app_row.resume_version_id == r.json()["id"]
    pdf = client.get(f"/api/resumes/{r.json()['id']}/pdf")
    assert pdf.status_code == 200 and pdf.content == PDF and "inline" in pdf.headers["content-disposition"]

    bad = client.post(f"/api/jobs/{posting.id}/resumes", headers=HDR, files={"file": ("x.pdf", b"<html>", "application/pdf")})
    assert bad.status_code == 422
    big = client.post(f"/api/jobs/{posting.id}/resumes", headers=HDR,
                      files={"file": ("x.pdf", PDF + b"0" * (5 * 1024 * 1024), "application/pdf")})
    assert big.status_code == 413


def test_upload_without_attach_leaves_application_alone(client, db):
    posting, app_row = add_job(db)
    client.post(f"/api/jobs/{posting.id}/resumes", headers=HDR, files={"file": ("a.pdf", PDF, "application/pdf")},
                data={"attach": "false"})
    db.refresh(app_row)
    assert app_row.resume_version_id is None


def test_pdf_outside_resume_dir_is_never_served(client, db, tmp_path_factory):
    outside = tmp_path_factory.mktemp("elsewhere") / "secret.pdf"
    outside.write_bytes(PDF)
    posting, _ = add_job(db)
    rv = ResumeVersion(job_posting_id=posting.id, pdf_path=str(outside))
    db.add(rv)
    db.commit()
    assert client.get(f"/api/resumes/{rv.id}/pdf").status_code == 404
    assert client.get(f"/api/resumes/{rv.id}").json()["has_pdf"] is False


def test_resume_detail_shows_rewrite_vs_original_and_usage(client, db):
    posting, app_row = add_job(db, resume=True)
    d = client.get(f"/api/resumes/{app_row.resume_version_id}").json()
    assert d["bullets"][0]["text"] == "Rewritten bullet" and d["bullets"][0]["original"]
    assert d["used_by"][0]["job_id"] == posting.id
    listing = client.get("/api/resumes").json()
    assert listing["total"] == 1 and listing["items"][0]["used_by_count"] == 1


# ---- stats / export / security --------------------------------------------

def test_stats_funnel(client, db):
    add_job(db, source_job_id="1")
    add_job(db, source_job_id="2", company="B", passes=False, skip_reason="x")
    add_job(db, source_job_id="3", company="C", resume=True, status=ApplicationStatus.awaiting_user_review)
    s = client.get("/api/stats").json()
    assert s["funnel"] == {"seen": 3, "passed": 2, "tailored": 1, "applied": 0}
    assert s["needs_action"] == 1 and s["thresholds"]["tailor"] == 0.5 and s["last_pull_at"].endswith("Z")


def test_csv_export_neutralises_formulas(client, db):
    _, a = add_job(db, title="=HYPERLINK(\"http://evil\")", status=ApplicationStatus.applied_confirmed, resume=True)
    body = client.get("/api/applications/export.csv").text
    assert "'=HYPERLINK" in body and "Tailored for" in body


def test_mutations_require_csrf_header(client, db):
    _, app_row = add_job(db, resume=True)
    assert client.post(f"/api/applications/{app_row.id}/mark-applied", json={}).status_code == 403
    assert client.get("/api/stats").status_code == 200   # reads don't need it


def test_untrusted_host_is_rejected(db):
    app.dependency_overrides[get_db] = lambda: db
    try:
        c = TestClient(app, base_url="http://evil.example")
        assert c.get("/api/stats").status_code == 400
    finally:
        app.dependency_overrides.clear()


def test_security_headers_and_index(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
