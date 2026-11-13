from app.ingestion.persistence import make_known_checker, persist_pipeline_results, upsert_job
from app.models.job import Application, ApplicationStatus, JobPosting, SourcePlatform
from tests.conftest import make_job


def test_new_job_seeds_matched_application(db):
    posting, outcome = upsert_job(db, make_job())
    assert outcome == "new"
    assert posting.dedup_key == "acme|python developer"
    assert db.query(Application).one().status == ApplicationStatus.matched


def test_failed_filter_is_skipped_with_reason(db):
    upsert_job(db, make_job(passes=False, skip_reason="Requires 5+ years experience (max 2)"))
    app_row = db.query(Application).one()
    assert app_row.status == ApplicationStatus.skipped
    assert "5+ years" in app_row.status_detail


def test_same_role_from_other_source_is_not_reinserted(db):
    first, _ = upsert_job(db, make_job())
    second, outcome = upsert_job(db, make_job(source=SourcePlatform.jooble, source_job_id="zzz",
                                              company="ACME", title="python developer (remote)"))
    assert outcome == "duplicate" and second.id == first.id
    assert db.query(JobPosting).count() == 1
    assert db.query(Application).count() == 1


def test_rerun_demotes_untouched_matched_but_not_tailored(db):
    upsert_job(db, make_job())
    upsert_job(db, make_job(passes=False, skip_reason="Title contains excluded keyword 'senior'"))
    assert db.query(Application).one().status == ApplicationStatus.skipped

    # promote back, then simulate it having been tailored: must not be touched again
    upsert_job(db, make_job())
    app_row = db.query(Application).one()
    assert app_row.status == ApplicationStatus.matched
    app_row.status = ApplicationStatus.tailored
    db.commit()
    upsert_job(db, make_job(passes=False, skip_reason="x"))
    assert db.query(Application).one().status == ApplicationStatus.tailored


def test_known_checker_matches_by_source_id_and_by_company_title(db):
    upsert_job(db, make_job(source_job_id="7"))
    is_known = make_known_checker(db)
    assert is_known(make_job(source_job_id="7"))                                   # same source + id
    assert is_known(make_job(source=SourcePlatform.jooble, source_job_id="other",
                             company="ACME Inc", title="python developer"))        # same role, other source
    assert not is_known(make_job(source_job_id="8", company="Elsewhere", title="Data Engineer"))
    assert not is_known(make_job(source_job_id="9", company="Unknown", title="Python Developer"))  # un-keyable company


def test_persist_summary_counts_and_isolates_bad_rows(db):
    jobs = [
        make_job(source_job_id="1"),
        make_job(source_job_id="2", company="Other", title="ML Engineer"),
        make_job(source_job_id="3", source=SourcePlatform.jooble, company="acme", title="Python Developer"),
        make_job(source_job_id=""),
        make_job(source_job_id="5", company="Third", title="NLP", apply_url=None),  # NOT NULL violation
        make_job(source_job_id="6", company="Fourth", title="AI Engineer"),
    ]
    summary = persist_pipeline_results(db, jobs)
    assert summary["new"] == 3 and summary["duplicate"] == 1
    assert summary["invalid"] == 1 and summary["failed"] == 1
    assert db.query(JobPosting).count() == 3  # bad row didn't poison the rest
