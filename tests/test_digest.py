import pytest

from app.applying import orchestrator
from app.core.config import settings
from app.ingestion.persistence import upsert_job
from app.models.job import Application, ApplicationStatus as S, ResumeVersion
from app.notify import digest, email_notifier
from tests.conftest import make_job


@pytest.fixture
def digest_mode(monkeypatch):
    monkeypatch.setattr(settings, "notify_mode", "digest")
    sent = []
    monkeypatch.setattr(email_notifier, "_send_email",
                        lambda subject, body, attachments=None: sent.append((subject, body, attachments)) or True)
    return sent


def _add(db, tmp_path, status, source_job_id, score=0.8, with_pdf=True, **overrides):
    posting, _ = upsert_job(db, make_job(source_job_id=source_job_id, company=f"Co{source_job_id}",
                                         match_score=score, **overrides))
    app_row = db.query(Application).filter_by(job_posting_id=posting.id).one()
    if with_pdf:
        pdf = tmp_path / f"{source_job_id}.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        rv = ResumeVersion(job_posting_id=posting.id, pdf_path=str(pdf))
        db.add(rv)
        db.commit()
        app_row.resume_version_id = rv.id
    app_row.status = status
    db.commit()
    return app_row


def test_digest_lists_jobs_best_first_attaches_resumes_and_marks_them_notified(db, tmp_path, digest_mode):
    low = _add(db, tmp_path, S.manual_needed, "1", score=0.55)
    high = _add(db, tmp_path, S.awaiting_user_review, "2", score=0.9)
    applied = _add(db, tmp_path, S.auto_applied, "3")
    _add(db, tmp_path, S.tailored, "4")      # not waiting on you yet
    _add(db, tmp_path, S.skipped, "5")

    result = digest.send_digest(db)

    assert result == {"sent": True, "jobs": 3, "attachments": 2}
    (subject, body, attachments), = digest_mode
    assert subject == "[Job Hunter] Daily digest: 2 need you, 1 applied"
    assert body.index("Co2") < body.index("Co1")           # higher match first
    assert "Co3" in body and "submitted for you" in body
    assert "Co4" not in body and "Co5" not in body
    assert len(attachments) == 2 and all(a.endswith(".pdf") for a in attachments)
    assert all(a.notified_at is not None for a in (low, high, applied))


def test_second_digest_sends_only_what_is_new(db, tmp_path, digest_mode):
    _add(db, tmp_path, S.manual_needed, "1")
    digest.send_digest(db)
    assert digest.send_digest(db) == {"sent": False, "jobs": 0}
    _add(db, tmp_path, S.manual_needed, "2")
    assert digest.send_digest(db)["jobs"] == 1
    assert len(digest_mode) == 2


def test_failed_send_leaves_jobs_for_the_next_digest(db, tmp_path, digest_mode, monkeypatch):
    app_row = _add(db, tmp_path, S.manual_needed, "1")
    monkeypatch.setattr(email_notifier, "_send_email", lambda *a, **k: False)
    assert digest.send_digest(db)["sent"] is False
    assert app_row.notified_at is None


def test_attachments_are_capped_and_missing_pdfs_are_not_claimed(db, tmp_path, digest_mode, monkeypatch):
    monkeypatch.setattr(settings, "digest_max_attachments", 1)
    _add(db, tmp_path, S.manual_needed, "1", score=0.9)
    _add(db, tmp_path, S.manual_needed, "2", score=0.8)
    gone = _add(db, tmp_path, S.manual_needed, "3", score=0.7)
    db.get(ResumeVersion, gone.resume_version_id).pdf_path = str(tmp_path / "deleted.pdf")
    db.commit()

    digest.send_digest(db)
    (_, body, attachments), = digest_mode
    assert len(attachments) == 1
    assert body.count("Tailored resume: attached") == 1


def test_digest_does_nothing_in_each_mode(db, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "notify_mode", "each")
    app_row = _add(db, tmp_path, S.manual_needed, "1")
    assert "skipped" in digest.send_digest(db)
    assert app_row.notified_at is None


def test_applying_pass_stays_quiet_in_digest_mode(db, monkeypatch):
    monkeypatch.setattr(settings, "notify_mode", "digest")
    mailed = []
    monkeypatch.setattr(email_notifier, "notify_manual_action_needed", lambda *a, **k: mailed.append(a) or True)
    monkeypatch.setattr(email_notifier, "notify_auto_applied", lambda *a, **k: mailed.append(a) or True)
    posting, _ = upsert_job(db, make_job())
    rv = ResumeVersion(job_posting_id=posting.id, pdf_path="resume.pdf")
    db.add(rv)
    db.commit()
    app_row = db.query(Application).filter_by(job_posting_id=posting.id).one()
    app_row.status, app_row.resume_version_id = S.tailored, rv.id
    db.commit()
    monkeypatch.setattr(orchestrator.browser_autofill, "autofill_application", lambda url, path: (True, "filled"))

    orchestrator.apply_to_job(db, app_row)

    assert app_row.status == S.awaiting_user_review
    assert mailed == [] and app_row.notified_at is None
