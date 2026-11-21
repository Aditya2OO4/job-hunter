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
    # Rejected by a cheap filter: counted in the summary, not saved.
    assert "2" not in by_id and stats["rejected_by_filter"] == {"title": 1}


def test_pipeline_past_deadline_still_scores_everything(monkeypatch):
    monkeypatch.setattr(settings, "ingest_deadline_seconds", -1)
    resolved = []
    monkeypatch.setattr(url_resolver, "upgrade_job_if_possible", lambda j: resolved.append(j) or j)
    _patch_sources(monkeypatch, {"adzuna": [make_job(source_job_id="1"), make_job(source_job_id="2", company="B")]})
    scored, stats = orchestrator.run_pipeline()
    assert len(scored) == 2 and not resolved and stats["resolve_deadline_hit"] is True


JD = "Requirements:\n- Python, FastAPI, PostgreSQL, Docker, Redis, Celery"


def test_pipeline_keeps_only_the_cap_and_ranks_priority_cities_first(monkeypatch):
    jobs = [make_job(source_job_id=str(i), company=f"Co{i}", location="Delhi", jd_raw_text=JD) for i in range(5)]
    jobs.append(make_job(source_job_id="pune", company="Pune Co", location="Pune", jd_raw_text=JD))
    _patch_sources(monkeypatch, {"adzuna": jobs})
    monkeypatch.setattr(url_resolver, "upgrade_job_if_possible", lambda j: j)
    scored, stats = orchestrator.run_pipeline(limit=3)
    selected = [j for j in scored if j["passes"]]
    assert len(selected) == 3 and "pune" in {j["source_job_id"] for j in selected}
    assert stats["passed"] == 6 and stats["selected"] == 3 and stats["deferred_over_cap"] == 3


def test_pipeline_default_cap_is_max_jobs_per_run(monkeypatch):
    monkeypatch.setattr(settings, "max_jobs_per_run", 2)
    jobs = [make_job(source_job_id=str(i), company=f"Co{i}", jd_raw_text=JD) for i in range(4)]
    _patch_sources(monkeypatch, {"adzuna": jobs})
    monkeypatch.setattr(url_resolver, "upgrade_job_if_possible", lambda j: j)
    scored, stats = orchestrator.run_pipeline()
    assert sum(j["passes"] for j in scored) == 2 and stats["deferred_over_cap"] == 2


def test_pipeline_skips_jobs_already_in_the_database(monkeypatch):
    jobs = [make_job(source_job_id=str(i), company=f"Co{i}", jd_raw_text=JD) for i in range(3)]
    _patch_sources(monkeypatch, {"adzuna": jobs})
    monkeypatch.setattr(url_resolver, "upgrade_job_if_possible", lambda j: j)
    scored, stats = orchestrator.run_pipeline(is_known=lambda j: j["source_job_id"] == "1")
    assert {j["source_job_id"] for j in scored} == {"0", "2"} and stats["already_seen"] == 1


def test_pipeline_does_not_re_resolve_jobs_read_straight_from_an_ats(monkeypatch):
    def boom(job):
        raise AssertionError("board jobs are already canonical")

    monkeypatch.setattr(url_resolver, "upgrade_job_if_possible", boom)
    _patch_sources(monkeypatch, {"company_boards": [make_job(source=SourcePlatform.greenhouse, jd_raw_text=JD)]})
    scored, _ = orchestrator.run_pipeline()
    assert scored[0]["passes"]


def test_pipeline_filters_old_and_out_of_range_jobs_before_scoring(monkeypatch):
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    old = make_job(source_job_id="old", company="A", jd_raw_text=JD, posted_at=now - timedelta(days=30))
    abroad = make_job(source_job_id="uk", company="B", jd_raw_text=JD, location="London, UK")
    us_remote = make_job(source_job_id="us", company="C", jd_raw_text=JD, location="Remote", remote=True, remote_region="USA")
    fresh = make_job(source_job_id="ok", company="D", jd_raw_text=JD, posted_at=now - timedelta(days=2))
    _patch_sources(monkeypatch, {"adzuna": [old, abroad, us_remote, fresh]})
    monkeypatch.setattr(url_resolver, "upgrade_job_if_possible", lambda j: j)
    scored, stats = orchestrator.run_pipeline()
    assert [j["source_job_id"] for j in scored] == ["ok"]
    assert stats["rejected_by_filter"] == {"posted": 1, "location": 1, "remote": 1}


def _ranked(*sources):
    return [{"source": s, "n": i} for i, s in enumerate(sources)]


def test_selection_caps_one_source_while_others_are_waiting(monkeypatch):
    monkeypatch.setattr(settings, "max_jobs_per_source", 2)
    A, G = SourcePlatform.adzuna, SourcePlatform.greenhouse
    ranked = _ranked(A, A, A, A, G, G)   # adzuna outranks everything
    selected, deferred = orchestrator.select_jobs(ranked, 4)
    assert [j["n"] for j in selected] == [0, 1, 4, 5]   # 2 adzuna + both greenhouse, still best first
    assert [j["n"] for j in deferred] == [2, 3]


def test_selection_backfills_when_only_one_source_has_jobs(monkeypatch):
    monkeypatch.setattr(settings, "max_jobs_per_source", 2)
    ranked = _ranked(*[SourcePlatform.adzuna] * 5)
    selected, deferred = orchestrator.select_jobs(ranked, 4)
    assert len(selected) == 4 and len(deferred) == 1   # the cap never leaves a run short


def test_selection_cap_of_zero_means_pure_rank_order(monkeypatch):
    monkeypatch.setattr(settings, "max_jobs_per_source", 0)
    ranked = _ranked(SourcePlatform.adzuna, SourcePlatform.adzuna, SourcePlatform.adzuna, SourcePlatform.lever)
    selected, _ = orchestrator.select_jobs(ranked, 3)
    assert [j["n"] for j in selected] == [0, 1, 2]
