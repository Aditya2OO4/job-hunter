from app.ingestion.persistence import upsert_job
from app.models.job import Application, ApplicationEvent, ApplicationStatus as S
from app.core.clock import utcnow
from tests.conftest import make_job


def _app(db, **overrides):
    posting, _ = upsert_job(db, make_job(**overrides))
    return db.query(Application).filter_by(job_posting_id=posting.id).one()


def _history(db, app_row):
    rows = db.query(ApplicationEvent).filter_by(application_id=app_row.id).order_by(ApplicationEvent.id).all()
    return [(e.kind, e.status) for e in rows]


def test_new_application_starts_the_timeline(db):
    app_row = _app(db)
    assert _history(db, app_row) == [("status", S.matched)]


def test_skipped_job_records_why(db):
    app_row = _app(db, passes=False, skip_reason="below threshold")
    event = db.query(ApplicationEvent).filter_by(application_id=app_row.id).one()
    assert event.status == S.skipped
    assert event.detail


def test_each_status_change_is_logged_in_order_with_its_detail(db):
    app_row = _app(db)
    app_row.status = S.tailored
    app_row.status_detail = "resume ready"
    db.commit()
    app_row.status = S.awaiting_user_review  # attribute expired by the commit above
    app_row.status_detail = "autofilled"
    db.commit()

    assert _history(db, app_row) == [("status", S.matched), ("status", S.tailored), ("status", S.awaiting_user_review)]
    assert [e.detail for e in app_row.events][1:] == ["resume ready", "autofilled"]


def test_setting_the_same_status_or_editing_notes_adds_nothing(db):
    app_row = _app(db)
    db.refresh(app_row)
    app_row.status = S.matched
    app_row.notes = "call them"
    db.commit()
    assert _history(db, app_row) == [("status", S.matched)]


def test_emailing_is_logged_once(db):
    app_row = _app(db)
    app_row.notified_at = utcnow()
    db.commit()
    assert _history(db, app_row) == [("status", S.matched), ("notified", None)]


def test_bootstrap_backfills_only_applications_without_history(db):
    import bootstrap_db

    old = _app(db, source_job_id="old")
    db.query(ApplicationEvent).delete()  # simulate a row from before the timeline existed
    db.commit()
    fresh = _app(db, source_job_id="fresh")
    old.status_detail = None

    assert bootstrap_db._backfill_events(db) == 1
    assert bootstrap_db._backfill_events(db) == 0  # idempotent
    assert _history(db, old) == [("status", S.matched)]
    assert _history(db, fresh) == [("status", S.matched)]
