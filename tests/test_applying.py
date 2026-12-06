from app.applying import api_submitters, browser_autofill, orchestrator
from app.applying import candidate as candidate_module
from app.applying.candidate import get_candidate
from app.core import locks
from app.core.config import settings
from app.ingestion.persistence import upsert_job
from app.models.job import Application, ApplicationStatus, ApplyType, ResumeVersion
from app.notify import email_notifier
from tests.conftest import make_job


def _tailored_app(db, **job_overrides):
    posting, _ = upsert_job(db, make_job(**job_overrides))
    rv = ResumeVersion(job_posting_id=posting.id, pdf_path="resume.pdf")
    db.add(rv)
    db.commit()
    app_row = db.query(Application).filter_by(job_posting_id=posting.id).one()
    app_row.status, app_row.resume_version_id = ApplicationStatus.tailored, rv.id
    db.commit()
    return app_row


def _stub_io(monkeypatch, autofill=(True, "filled")):
    calls = {"api": 0, "autofill": 0, "mail": []}

    def api(job, path):
        calls["api"] += 1
        return True, "ok"

    def fill(url, path):
        calls["autofill"] += 1
        return autofill

    monkeypatch.setattr(orchestrator, "_attempt_api_submit", api)
    monkeypatch.setattr(browser_autofill, "autofill_application", fill)
    monkeypatch.setattr(email_notifier, "notify_manual_action_needed",
                        lambda j, a, d, p=None: calls["mail"].append(p) or True)
    monkeypatch.setattr(email_notifier, "notify_auto_applied", lambda j, a: True)
    return calls


def test_api_submit_is_off_by_default_and_goes_to_autofill(db, monkeypatch):
    calls = _stub_io(monkeypatch)
    app_row = _tailored_app(db, apply_type=ApplyType.api_submit, match_score=0.9)
    orchestrator.apply_to_job(db, app_row)
    assert calls["api"] == 0 and calls["autofill"] == 1
    assert app_row.status == ApplicationStatus.awaiting_user_review
    assert calls["mail"] == ["resume.pdf"]  # resume attached to the email
    assert app_row.notified_at is not None


def test_api_submit_runs_when_enabled(db, monkeypatch):
    monkeypatch.setattr(settings, "enable_api_submit", True)
    calls = _stub_io(monkeypatch)
    app_row = _tailored_app(db, apply_type=ApplyType.api_submit, match_score=0.9)
    orchestrator.apply_to_job(db, app_row)
    assert calls["api"] == 1 and calls["autofill"] == 0
    assert app_row.status == ApplicationStatus.auto_applied


def test_already_handled_application_is_not_applied_again(db, monkeypatch):
    calls = _stub_io(monkeypatch)
    app_row = _tailored_app(db, match_score=0.9)
    app_row.status = ApplicationStatus.auto_applied
    db.commit()
    orchestrator.apply_to_job(db, app_row)
    assert calls["autofill"] == 0 and calls["api"] == 0 and calls["mail"] == []


def test_failed_autofill_falls_back_to_manual_needed(db, monkeypatch):
    _stub_io(monkeypatch, autofill=(False, "no fields"))
    app_row = _tailored_app(db, match_score=0.9)
    orchestrator.apply_to_job(db, app_row)
    assert app_row.status == ApplicationStatus.manual_needed


def _placeholder_candidate(monkeypatch):
    """A resume_master.json candidate block with no email and a placeholder LinkedIn (the real file has both filled in)."""
    monkeypatch.setattr(candidate_module, "load_resume_master", lambda: {
        "candidate": {"name": "Aditya Sunil Nalla", "phone": "+91 1", "linkedin": "LinkedIn", "github": "https://github.com/x"}
    })


def test_candidate_drops_placeholder_linkedin_and_uses_fallback_email(monkeypatch):
    _placeholder_candidate(monkeypatch)
    c = get_candidate()
    assert c.linkedin is None            # "LinkedIn" is not a URL
    assert c.email == "me@example.com"   # NOTIFY_EMAIL_TO fallback
    assert (c.first_name, c.last_name) == ("Aditya", "Sunil Nalla")


def test_candidate_reads_email_and_linkedin_from_resume_master():
    c = get_candidate()
    assert c.email == "naditya1412@gmail.com"
    assert c.linkedin == "https://www.linkedin.com/in/aditya-nalla-393709256/"


def test_api_submitters_use_candidate_fields(monkeypatch, tmp_path):
    _placeholder_candidate(monkeypatch)
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"%PDF")
    sent = {}

    class R:
        status_code = 200
        text = ""

    def post(url, data, files, timeout):
        sent["data"] = data
        return R()

    monkeypatch.setattr(api_submitters.httpx, "post", post)
    assert api_submitters.submit_greenhouse("acme", "1", str(pdf))[0]
    assert sent["data"]["first_name"] == "Aditya" and sent["data"]["email"] == "me@example.com"


def test_notifier_attaches_resume_and_is_honest(monkeypatch, tmp_path):
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(settings, "smtp_username", "u@example.com")
    captured = {}

    class FakeSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def starttls(self): pass
        def login(self, *a): pass
        def send_message(self, msg): captured["msg"] = msg

    monkeypatch.setattr(email_notifier.smtplib, "SMTP", FakeSMTP)

    class J:
        title, company, location, match_score, apply_url = "Dev", "Acme", "Pune", 0.8, "https://x"

    class A:
        status = ApplicationStatus.awaiting_user_review

    assert email_notifier.notify_manual_action_needed(J, A, "r", str(pdf))
    parts = captured["msg"].get_payload()
    assert any(p.get_filename() == "r.pdf" for p in parts)
    body = parts[0].get_payload()
    assert "not kept open" in body and "just review and hit submit" not in body


class FakeRedis:
    def __init__(self):
        self.store = {}

    def set(self, k, v, nx=False, ex=None):
        if nx and k in self.store:
            return None
        self.store[k] = v
        return True

    def delete(self, k):
        self.store.pop(k, None)


def test_task_lock_blocks_overlap_and_releases(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(locks, "_redis", lambda: fake)
    with locks.task_lock("t") as first:
        with locks.task_lock("t") as second:
            assert first is True and second is False
    with locks.task_lock("t") as third:
        assert third is True


def test_task_lock_fails_closed_when_redis_down(monkeypatch):
    def down():
        raise locks.redis.RedisError("down")

    monkeypatch.setattr(locks, "_redis", down)
    with locks.task_lock("t") as acquired:
        assert acquired is False


def test_lock_released_even_if_body_raises(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(locks, "_redis", lambda: fake)
    try:
        with locks.task_lock("t"):
            raise ValueError("boom")
    except ValueError:
        pass
    assert fake.store == {}


def _stub_submit(monkeypatch, outcome, detail="d"):
    monkeypatch.setattr(settings, "auto_submit", True)
    calls = _stub_io(monkeypatch)
    seen = []
    monkeypatch.setattr(browser_autofill, "submit_application", lambda url, path: seen.append(url) or (outcome, detail))
    return calls, seen


def test_auto_submit_marks_applied_when_the_page_confirms(db, monkeypatch):
    calls, seen = _stub_submit(monkeypatch, "submitted")
    app_row = _tailored_app(db, match_score=0.9, apply_url="https://boards.greenhouse.io/acme/jobs/123")
    orchestrator.apply_to_job(db, app_row)
    assert app_row.status == ApplicationStatus.auto_applied and app_row.applied_at is not None
    assert seen and calls["autofill"] == 0


def test_auto_submit_falls_back_to_autofill_when_not_possible(db, monkeypatch):
    calls, _ = _stub_submit(monkeypatch, "not_submitted", "CAPTCHA")
    app_row = _tailored_app(db, match_score=0.9, apply_url="https://boards.greenhouse.io/acme/jobs/123")
    orchestrator.apply_to_job(db, app_row)
    assert app_row.status == ApplicationStatus.awaiting_user_review and calls["autofill"] == 1


def test_unconfirmed_submit_is_not_retried_or_counted_as_applied(db, monkeypatch):
    calls, _ = _stub_submit(monkeypatch, "unconfirmed", "check your inbox")
    app_row = _tailored_app(db, match_score=0.9, apply_url="https://boards.greenhouse.io/acme/jobs/123")
    orchestrator.apply_to_job(db, app_row)
    assert app_row.status == ApplicationStatus.manual_needed and calls["autofill"] == 0


def test_auto_submit_skips_non_ats_pages_and_low_scores(db, monkeypatch):
    calls, seen = _stub_submit(monkeypatch, "submitted")
    orchestrator.apply_to_job(db, _tailored_app(db, match_score=0.9, apply_url="https://example.com/careers/1"))
    orchestrator.apply_to_job(db, _tailored_app(db, match_score=0.6, apply_url="https://boards.greenhouse.io/acme/jobs/9"))
    assert seen == []


def test_lever_form_url_gets_apply_suffix():
    from app.models.job import SourcePlatform
    assert orchestrator._form_url("https://jobs.lever.co/acme/abc-123?lever-source=x", SourcePlatform.lever)         == "https://jobs.lever.co/acme/abc-123/apply"


def test_aggregator_link_is_resolved_to_the_ats_page_before_submitting(db, monkeypatch):
    calls, seen = _stub_submit(monkeypatch, "submitted")
    monkeypatch.setattr(orchestrator, "resolve_redirect", lambda url: "https://boards.greenhouse.io/acme/jobs/123")
    app_row = _tailored_app(db, match_score=0.9, apply_url="https://www.adzuna.in/land/ad/42?se=x")
    orchestrator.apply_to_job(db, app_row)
    assert seen == ["https://boards.greenhouse.io/acme/jobs/123"]
    assert app_row.job_posting.apply_url == "https://boards.greenhouse.io/acme/jobs/123"
    assert app_row.status == ApplicationStatus.auto_applied


def test_unresolvable_aggregator_link_is_left_alone(db, monkeypatch):
    calls, seen = _stub_submit(monkeypatch, "submitted")
    monkeypatch.setattr(orchestrator, "resolve_redirect", lambda url: None)
    app_row = _tailored_app(db, match_score=0.9, apply_url="https://www.adzuna.in/land/ad/42")
    orchestrator.apply_to_job(db, app_row)
    assert seen == [] and app_row.job_posting.apply_url == "https://www.adzuna.in/land/ad/42"


def test_resolve_redirect_finds_ats_link(monkeypatch):
    import httpx
    from app.ingestion import url_resolver

    class Resp:
        def __init__(self, url, text):
            self.url, self.text = httpx.URL(url), text

    pages = {
        "https://www.adzuna.in/land/ad/1": Resp("https://jobs.lever.co/acme/abc-123", ""),
        "https://www.adzuna.in/land/ad/2": Resp("https://www.adzuna.in/details/2",
                                                '<a href="https://boards.greenhouse.io/acme/jobs/77">Apply</a>'),
        "https://www.adzuna.in/land/ad/3": Resp("https://www.adzuna.in/details/3", "<p>nothing</p>"),
        "https://www.adzuna.in/land/ad/4": Resp("https://careers.example.com/job/4", ""),
    }
    monkeypatch.setattr(httpx, "get", lambda url, **kw: pages[url])
    assert url_resolver.resolve_redirect("https://www.adzuna.in/land/ad/1") == "https://jobs.lever.co/acme/abc-123"
    assert url_resolver.resolve_redirect("https://www.adzuna.in/land/ad/2") == "https://boards.greenhouse.io/acme/jobs/77"
    assert url_resolver.resolve_redirect("https://www.adzuna.in/land/ad/3") is None
    assert url_resolver.resolve_redirect("https://www.adzuna.in/land/ad/4") == "https://careers.example.com/job/4"
    assert url_resolver.is_aggregator_url("https://www.adzuna.in/x") and not url_resolver.is_aggregator_url("https://jobs.lever.co/a/b")
