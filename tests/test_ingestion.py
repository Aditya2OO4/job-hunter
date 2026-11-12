from app.core.config import settings
from app.ingestion import greenhouse, lever, orchestrator, url_resolver
from app.models.job import ApplyType, SourcePlatform
from tests.conftest import make_job


def test_board_fetched_once_per_run(monkeypatch):
    calls = []
    board = [
        {"id": 1, "title": "A", "absolute_url": "u", "content": "python"},
        {"id": 2, "title": "B", "absolute_url": "u", "content": "go"},
    ]
    monkeypatch.setattr(greenhouse, "fetch_company_jobs", lambda slug: calls.append(slug) or board)
    url_resolver.clear_cache()
    for jid in (1, 2, 1):
        r = url_resolver.resolve(f"https://boards.greenhouse.io/acme/jobs/{jid}")
        assert r["source"] == SourcePlatform.greenhouse
    assert calls == ["acme"]


def test_lever_resolution_uses_cache(monkeypatch):
    calls = []
    monkeypatch.setattr(lever, "fetch_company_jobs",
                        lambda slug: calls.append(slug) or [{"id": "abc-1", "text": "Dev", "categories": {}}])
    url_resolver.clear_cache()
    assert url_resolver.resolve("https://jobs.lever.co/acme/abc-1")["apply_type"] == ApplyType.api_submit
    url_resolver.resolve("https://jobs.lever.co/acme/abc-1")
    assert calls == ["acme"]


def test_resolver_network_error_does_not_abort(monkeypatch):
    def boom(slug):
        raise RuntimeError("network down")

    monkeypatch.setattr(greenhouse, "fetch_company_jobs", boom)
    url_resolver.clear_cache()
    job = make_job(apply_url="https://boards.greenhouse.io/acme/jobs/1")
    assert url_resolver.upgrade_job_if_possible(job) is job


def _patch_sources(monkeypatch, jobs_by_source):
    def mk(items):
        def fetch():
            if isinstance(items, Exception):
                raise items
            return items
        return fetch

    monkeypatch.setattr(orchestrator, "SOURCES", tuple((n, mk(i)) for n, i in jobs_by_source.items()))


def test_pipeline_reports_dead_source_and_filters(monkeypatch):
    jd = "python fastapi postgresql docker redis"
    good = make_job(source_job_id="1", title="Python Developer", jd_raw_text=jd)
    senior = make_job(source_job_id="2", company="Big", title="Senior Python Developer", jd_raw_text=jd)
    _patch_sources(monkeypatch, {"adzuna": [good, senior], "jooble": RuntimeError("401")})
    monkeypatch.setattr(url_resolver, "upgrade_job_if_possible", lambda j: j)
    scored, stats = orchestrator.run_pipeline()
    assert stats["per_source"]["adzuna"] == 2 and stats["per_source"]["jooble"].startswith("error")
    by_id = {j["source_job_id"]: j for j in scored}
    assert by_id["1"]["passes"] is True
    assert by_id["2"]["passes"] is False and "senior" in by_id["2"]["skip_reason"]


def test_pipeline_past_deadline_still_scores_everything(monkeypatch):
    monkeypatch.setattr(settings, "ingest_deadline_seconds", -1)
    resolved = []
    monkeypatch.setattr(url_resolver, "upgrade_job_if_possible", lambda j: resolved.append(j) or j)
    _patch_sources(monkeypatch, {"adzuna": [make_job(source_job_id="1"), make_job(source_job_id="2", company="B")]})
    scored, stats = orchestrator.run_pipeline()
    assert len(scored) == 2 and not resolved and stats["resolve_deadline_hit"] is True
