"""
End-to-end: the real dashboard served by uvicorn, driven by headless Chromium.
Skipped when Chromium isn't installed (playwright install chromium).
"""
import socket
import threading
import time

import pytest
import uvicorn
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import serializers as ser
from app.api.main import app
from app.core.db import Base, get_db
from app.ingestion.persistence import upsert_job
from app.models.job import Application, ApplicationStatus as S, ApplyType, PullRun, PullRunJob, ResumeVersion
from tests.conftest import make_job

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect  # polling assertions; wait_for_function would eval a string, which our CSP forbids
PDF = b"%PDF-1.4\n%e2e\n"
XSS_TITLE = '<img src=x onerror="window.__pwned=1"> Hacker'


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(ser, "RESUME_ROOT", tmp_path.resolve())
    monkeypatch.setattr(ser, "UPLOAD_DIR", tmp_path.resolve() / "uploads")
    engine = create_engine(f"sqlite:///{tmp_path / 'e2e.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)

    def override():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override

    def add(db, status, with_resume, **kw):
        posting, _ = upsert_job(db, make_job(**kw))
        row = db.query(Application).filter_by(job_posting_id=posting.id).one()
        row.status = status
        if with_resume:
            pdf = tmp_path / f"{posting.id}.pdf"
            pdf.write_bytes(PDF)
            rv = ResumeVersion(job_posting_id=posting.id, pdf_path=str(pdf), origin="tailored")
            db.add(rv)
            db.commit()
            row.resume_version_id = rv.id
        db.commit()
        return posting

    with Session() as db:
        add(db, S.manual_needed, True, source_job_id="a", company="Alpha", title="Python Dev", match_score=0.8)
        add(db, S.matched, False, source_job_id="b", company="Beta", title="NLP Engineer", match_score=0.6)
        add(db, S.applied_confirmed, True, source_job_id="c", company="Gamma", title="ML Intern", match_score=0.55)
        add(db, S.manual_needed, True, source_job_id="x", company="Evil Corp", title=XSS_TITLE,
            apply_url="javascript:window.__pwned=2", match_score=0.7, jd_raw_text="<script>window.__pwned=3</script> python")

        run = PullRun(stats={"pulled": 9, "per_source": {"adzuna": 7, "remoteok": 2, "jooble": "error: 403"}})
        run.jobs.append(PullRunJob(bucket="selected", source="adzuna", title="Pulled Role", company="Delta",
                                   apply_url="https://delta.test/1", match_score=0.7))
        run.jobs.append(PullRunJob(
            bucket="over_cap", source="adzuna", title="Capped Role", company="Epsilon", apply_url="https://epsilon.test/1",
            match_score=0.9, matched_skills=["python"],
            snapshot={"source_job_id": "cap-1", "apply_type": "link_only", "jd_raw_text": "python and fastapi",
                      "match_breakdown": {"matched_skills": ["python", "fastapi"], "passes_threshold": True}},
        ))
        db.add(run)
        db.commit()

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)
    app.dependency_overrides.clear()


@pytest.fixture
def page(site):
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"chromium unavailable: {e}")
        pg = browser.new_context(viewport={"width": 1300, "height": 900}).new_page()
        pg.errors = []
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        yield pg
        browser.close()


def test_mark_applied_with_uploaded_resume_moves_job_and_records_resume(page, site, tmp_path):
    page.goto(site + "/#/action")
    page.wait_for_selector("tbody tr")
    assert page.locator("tbody tr").count() == 2
    page.locator("tbody tr", has_text="Python Dev").get_by_role("button", name="Mark applied").click()

    page.wait_for_selector("#rd-form")
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(PDF)
    page.set_input_files("#rd-file", str(cv))
    page.fill("#rd-label", "My own CV")
    assert page.locator('input[value="__upload"]').is_checked()   # picking a file selects its option
    page.click("#rd-submit")
    page.wait_for_selector(".toast:has-text('Marked as applied')")

    expect(page.locator("tbody tr", has_text="Python Dev")).to_have_count(0)   # left the action queue
    page.goto(site + "/#/applied")
    page.wait_for_selector("tbody tr")
    row = page.locator("tbody tr", has_text="Python Dev")
    assert "My own CV" in row.inner_text() and "Applied" in row.inner_text()
    assert page.locator(".tab", has_text="Needs action").inner_text().split()[-1] == "1"

    csv_text = page.request.get(site + "/api/applications/export.csv").text()
    assert "My own CV" in csv_text and "Python Dev" in csv_text
    assert not page.errors


def test_filters_sorting_and_state_survive_reload(page, site):
    page.goto(site + "/#/jobs")
    page.wait_for_selector("tbody tr")
    assert page.locator("tbody tr").count() == 4
    page.fill('[data-filter="q"]', "nlp")
    expect(page.locator("tbody tr")).to_have_count(1)
    assert "NLP Engineer" in page.locator("tbody").inner_text()
    page.reload()
    page.wait_for_selector("tbody tr")
    assert page.input_value('[data-filter="q"]') == "nlp" and page.locator("tbody tr").count() == 1

    page.fill('[data-filter="q"]', "")
    expect(page.locator("tbody tr")).to_have_count(4)
    page.click("thead button[data-sort='score']")
    expect(page.locator("th[aria-sort=descending] button[data-sort=score]")).to_have_count(1)
    first = page.locator("tbody tr").first.inner_text()
    assert "Python Dev" in first   # highest score (80%)


def test_untrusted_job_content_is_inert(page, site):
    page.goto(site + "/#/action")
    page.wait_for_selector("tbody tr")
    page.locator("tbody tr", has_text="Hacker").click()
    page.wait_for_selector(".d-title")
    assert XSS_TITLE in page.locator(".d-title").inner_text()          # shown as text
    assert page.locator("main img, #drawer img").count() == 0          # never parsed as markup
    assert page.locator("#drawer .jd script").count() == 0
    assert page.locator('#drawer a:has-text("Open job posting")').count() == 0   # javascript: link refused
    page.wait_for_timeout(300)
    assert page.evaluate("window.__pwned") is None and not page.errors


def test_change_resume_then_undo_applied(page, site):
    page.goto(site + "/#/applied")
    page.wait_for_selector("tbody tr")
    page.locator("tbody tr", has_text="ML Intern").click()
    page.wait_for_selector(".d-title")
    assert "Tailored for Gamma" in page.locator("#drawer .resume-card").inner_text()

    page.get_by_role("button", name="Change resume").click()
    page.wait_for_selector("#rd-form")
    page.select_option("#rd-other", label="Tailored for Alpha, Python Dev")
    assert page.locator('input[value="__other"]').is_checked()
    page.click("#rd-submit")
    page.wait_for_selector(".toast:has-text('Resume updated')")
    expect(page.locator("#drawer .resume-card")).to_contain_text("Tailored for Alpha")

    page.once("dialog", lambda d: d.accept())
    page.get_by_role("button", name="Undo applied").click()
    page.wait_for_selector("#drawer .chip:has-text('Apply manually')")
    assert page.locator("#drawer input[type=date]").count() == 0       # no applied date any more
    history = page.locator("#drawer .timeline li")
    expect(history.first).to_contain_text("Needs a manual apply")     # newest step on top
    expect(history.first).to_contain_text("from the dashboard")
    assert page.locator("#drawer .timeline li").count() >= 2
    assert not page.errors


def test_keyboard_opens_and_escape_closes_drawer(page, site):
    page.goto(site + "/#/jobs")
    page.wait_for_selector("tbody tr")
    page.locator("tbody tr", has_text="NLP Engineer").focus()
    page.keyboard.press("Enter")
    page.wait_for_selector("#drawer.on .d-title")
    assert "job=" in page.url
    page.keyboard.press("Escape")
    expect(page.locator("#drawer")).not_to_have_class("drawer on")
    assert "job=" not in page.url


def test_pull_page_shows_jobs_fetched_per_source_and_flags_failures(page, site):
    page.goto(site + "/#/pulls")
    page.locator("tbody tr").first.click()
    page.wait_for_selector(".sources")
    sources = page.locator(".sources li")
    assert sources.all_inner_texts() == ["adzuna 7", "remoteok 2", "jooble failed"]
    expect(page.locator(".sources .src-bad")).to_have_count(1)
    assert page.locator(".sources .src-bad").get_attribute("title") == "error: 403"
    assert not page.errors


def test_tailor_button_saves_an_over_cap_job_and_opens_it(page, site, tmp_path, monkeypatch):
    from app.tailoring import orchestrator as tailoring

    pdf = tmp_path / "capped.pdf"
    pdf.write_bytes(PDF)
    monkeypatch.setattr(tailoring, "rewrite_bullets", lambda bullets, jd: {b["id"]: b["text"] for b in bullets})
    monkeypatch.setattr(tailoring, "generate_resume_pdf", lambda sections, mapping, **kw: str(pdf))

    page.goto(site + "/#/pulls")
    page.locator("tbody tr").first.click()
    page.wait_for_selector(".sources")
    capped = page.locator("tbody tr", has_text="Capped Role")
    expect(capped.get_by_role("button", name="Tailor resume")).to_have_count(1)
    expect(page.locator("tbody tr", has_text="Pulled Role").get_by_role("button", name="Tailor resume")).to_have_count(0)

    capped.get_by_role("button", name="Tailor resume").click()
    page.wait_for_selector("#drawer.on .d-title")
    assert "job=" in page.url
    expect(page.locator("#drawer")).to_contain_text("Capped Role")
    expect(page.locator("tbody tr", has_text="Capped Role").get_by_role("button", name="Tailor resume")).to_have_count(0)
    expect(page.locator("tbody tr", has_text="Capped Role")).to_contain_text("Resume ready")
    assert not page.errors
