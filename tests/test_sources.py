import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from app.core.config import settings
from app.ingestion import ashby, company_boards, greenhouse, lever, remote_boards, smartrecruiters
from app.ingestion.common import company_name, parse_dt
from app.models.job import ApplyType, SourcePlatform


def iso_days_ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_parse_dt_accepts_iso_rfc822_and_epochs():
    assert parse_dt("2026-11-11T09:11:58") == datetime(2026, 11, 11, 9, 11, 58, tzinfo=timezone.utc)
    assert parse_dt("Mon, 19 Oct 2026 10:01:21 +0000") == datetime(2026, 10, 19, 10, 1, 21, tzinfo=timezone.utc)
    assert parse_dt("1794571310").year == 2026
    assert parse_dt(1794571310000).year == 2026  # milliseconds (Lever)
    assert parse_dt("not a date") is None and parse_dt(None) is None


def test_company_names():
    assert company_name("purestorage") == "Pure Storage"
    assert company_name("some-new-co") == "Some New Co"


def test_remotive_normalization():
    job = remote_boards.normalize_remotive({
        "id": 7, "url": "https://remotive.com/x", "title": "Python Dev", "company_name": "Acme",
        "candidate_required_location": "USA", "description": "<p>hi</p>", "publication_date": "2026-11-11T09:11:58",
    })
    assert job["source"] == SourcePlatform.remotive and job["remote"] and job["remote_region"] == "USA"
    assert job["source_job_id"] == "7" and job["posted_at"].tzinfo is not None


def test_himalayas_empty_restriction_means_worldwide():
    job = remote_boards.normalize_himalayas({
        "guid": "https://himalayas.app/j/1", "applicationLink": "https://himalayas.app/j/1", "title": "ML Engineer",
        "companyName": "Acme", "locationRestrictions": [], "description": "d", "pubDate": 1794571310,
    })
    assert job["remote_region"] == "Worldwide" and job["posted_at"].year == 2026
    restricted = remote_boards.normalize_himalayas({"guid": "g", "title": "t", "locationRestrictions": ["United States"]})
    assert restricted["remote_region"] == "United States"


def test_jobicy_normalization():
    job = remote_boards.normalize_jobicy({
        "id": 5, "url": "u", "jobTitle": "Data Engineer", "companyName": "Acme", "jobGeo": "Anywhere",
        "jobDescription": "d", "pubDate": "2026-11-12T17:00:35+00:00",
    })
    assert job["source"] == SourcePlatform.jobicy and job["remote_region"] == "Anywhere" and job["title"] == "Data Engineer"


def test_weworkremotely_item_parsing():
    item = ET.fromstring(
        "<item><title>Acme: Backend Engineer</title><region>Anywhere in the World</region>"
        "<pubDate>Mon, 19 Oct 2026 10:01:21 +0000</pubDate><guid>https://wwr/1</guid><link>https://wwr/1</link>"
        "<description>desc</description></item>"
    )
    job = remote_boards.normalize_wwr(item)
    assert (job["company"], job["title"], job["remote_region"]) == ("Acme", "Backend Engineer", "Anywhere in the World")
    assert job["source"] == SourcePlatform.weworkremotely


def test_greenhouse_uses_first_published_and_company_name():
    job = greenhouse.normalize_job("acme", {
        "id": 1, "title": "Dev", "absolute_url": "u", "location": {"name": "Pune, India"}, "content": "c",
        "first_published": "2026-11-01T10:00:00-05:00", "updated_at": "2026-11-12T10:00:00-05:00", "company_name": "Acme Inc",
    })
    assert job["company"] == "Acme Inc" and job["posted_at"].day == 1 and not job["remote"]
    assert job["apply_type"] == ApplyType.api_submit


def test_lever_description_includes_requirement_lists_and_workplace_type():
    job = lever.normalize_job("cred", {
        "id": "a", "text": "Engineer", "hostedUrl": "h", "createdAt": 1794571310000, "workplaceType": "remote",
        "categories": {"location": "Bengaluru"}, "descriptionPlain": "Intro",
        "lists": [{"text": "Requirements", "content": "<li>Python</li>"}], "additionalPlain": "Perks",
    })
    assert "Python" in job["jd_raw_text"] and "Intro" in job["jd_raw_text"] and "Perks" in job["jd_raw_text"]
    assert job["remote"] and job["company"] == "CRED" and job["posted_at"].year == 2026


def test_ashby_surfaces_the_indian_office_of_a_multi_location_posting():
    raw = {"id": "x", "title": "ML Engineer", "location": "San Francisco", "secondaryLocations": [{"location": "Bengaluru, India"}],
           "publishedAt": "2026-11-10T00:00:00.000+00:00", "descriptionHtml": "<p>d</p>", "jobUrl": "j", "isRemote": False}
    assert ashby.normalize_job("openai", raw, preferred_location="Bengaluru, India")["location"] == "Bengaluru, India"
    assert ashby.normalize_job("openai", raw)["location"] == "San Francisco"
    assert ashby.normalize_job("openai", raw)["apply_type"] == ApplyType.link_only


def test_smartrecruiters_normalizes_location_description_and_link():
    raw = {"id": "7440", "name": "Machine Learning Engineer", "company": {"name": "Freshworks"},
           "releasedDate": "2026-11-19T09:34:39.506Z", "location": {"city": "Bengaluru", "country": "in", "remote": False,
                                                                     "fullLocation": "Bengaluru, , India"},
           "postingUrl": "https://jobs.smartrecruiters.com/Freshworks/7440-ml",
           "jobAd": {"sections": {"companyDescription": {"title": "Company", "text": "<p>About us</p>"},
                                  "jobDescription": {"title": "Job", "text": "<p>Build Python services</p>"},
                                  "qualifications": {"title": "You", "text": "<p>0-2 years</p>"}}}}
    job = smartrecruiters.normalize_job("Freshworks", raw)
    assert job["source"] == SourcePlatform.smartrecruiters and job["apply_type"] == ApplyType.link_only
    assert job["source_job_id"] == "7440" and job["company"] == "Freshworks" and job["remote"] is False
    assert job["location"] == "Bengaluru, India" and job["posted_at"].year == 2026
    assert "Python services" in job["jd_raw_text"] and "0-2 years" in job["jd_raw_text"]
    assert "About us" not in job["jd_raw_text"]  # company boilerplate is skipped


def test_smartrecruiters_listing_without_a_url_or_full_location_still_normalizes():
    raw = {"id": "9", "name": "Backend Engineer", "location": {"city": "Pune", "country": "in", "remote": True}}
    job = smartrecruiters.normalize_job("Acme", raw)
    assert job["apply_url"] == "https://jobs.smartrecruiters.com/Acme/9" and job["location"] == "Pune, IN"
    assert job["remote"] is True and job["company"] == "Acme" and job["jd_raw_text"] == ""


def test_smartrecruiters_listing_pages_until_everything_is_read(monkeypatch):
    pages = {0: {"totalFound": 150, "content": [{"id": str(i)} for i in range(100)]},
             100: {"totalFound": 150, "content": [{"id": str(i)} for i in range(100, 150)]}}
    seen = []
    monkeypatch.setattr(smartrecruiters, "get_json", lambda url, params=None, **kw: seen.append(params) or pages[params["offset"]])
    assert len(smartrecruiters.fetch_company_postings("Acme")) == 150
    assert [p["offset"] for p in seen] == [0, 100] and seen[0]["country"] == "in"


def test_greenhouse_board_downloads_descriptions_only_for_jobs_worth_reading(monkeypatch):
    def job(i, title, location, days):
        return {"id": i, "title": title, "location": {"name": location}, "first_published": iso_days_ago(days),
                "absolute_url": "u"}

    index = [
        job(1, "Python Backend Engineer", "Pune, India", 3),         # keep
        job(2, "Python Backend Engineer", "Pune, India", 45),        # too old
        job(3, "Python Backend Engineer", "Austin, TX", 2),          # wrong place
        job(4, "Account Executive", "Pune, India", 2),               # role family can't match
        job(5, "Senior Data Engineer", "Mumbai, India", 2),          # too senior
        job(6, "ML Engineer", "Remote - US", 2),                     # remote but US only
    ]
    fetched = []
    monkeypatch.setattr(greenhouse, "fetch_company_jobs", lambda slug, content=True: index)
    monkeypatch.setattr(greenhouse, "fetch_job_detail", lambda slug, i: fetched.append(i) or {"content": "<p>python</p>"})
    jobs = company_boards.fetch_greenhouse_board("acme")
    assert fetched == [1] and [j["source_job_id"] for j in jobs] == ["1"]
    assert jobs[0]["jd_raw_text"] == "<p>python</p>"


def test_lever_board_applies_the_same_prefilter(monkeypatch):
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    lever_raw = [
        {"id": "keep", "text": "Software Engineer", "categories": {"location": "Hyderabad"}, "createdAt": now_ms,
         "descriptionPlain": "d", "hostedUrl": "h"},
        {"id": "far", "text": "Software Engineer", "categories": {"location": "Paris"}, "createdAt": now_ms,
         "descriptionPlain": "d", "hostedUrl": "h"},
        {"id": "sales", "text": "Sales Manager", "categories": {"location": "Hyderabad"}, "createdAt": now_ms,
         "descriptionPlain": "d", "hostedUrl": "h"},
    ]
    monkeypatch.setattr(lever, "fetch_company_jobs", lambda slug: lever_raw)
    assert [j["source_job_id"] for j in company_boards.fetch_lever_board("x")] == ["keep"]


def test_ashby_board_keeps_the_indian_office_and_drops_the_rest(monkeypatch):
    def raw(i, location, secondary=()):
        return {"id": i, "title": "Machine Learning Engineer", "location": location,
                "secondaryLocations": [{"location": s} for s in secondary], "publishedAt": iso_days_ago(2),
                "descriptionHtml": "d", "jobUrl": "j"}

    monkeypatch.setattr(ashby, "fetch_company_jobs", lambda slug: [
        raw("both", "San Francisco", ["Bengaluru, India"]), raw("us-only", "New York"), raw("india", "Pune, India"),
    ])
    jobs = {j["source_job_id"]: j for j in company_boards.fetch_ashby_board("acme")}
    assert set(jobs) == {"both", "india"} and jobs["both"]["location"] == "Bengaluru, India"


def test_smartrecruiters_board_prefilters_then_downloads_descriptions_for_the_survivors(monkeypatch):
    def posting(i, name, city, days, remote=False):
        return {"id": i, "name": name, "company": {"name": "Acme"}, "releasedDate": iso_days_ago(days),
                "location": {"city": city, "country": "in", "remote": remote, "fullLocation": f"{city}, , India"}}

    listing = [
        posting("keep", "Python Backend Engineer", "Pune", 3),
        posting("old", "Python Backend Engineer", "Pune", 40),
        posting("sales", "Account Executive", "Pune", 2),
        posting("senior", "Senior Data Engineer", "Mumbai", 2),
    ]
    fetched = []
    monkeypatch.setattr(smartrecruiters, "fetch_company_postings", lambda cid: listing)
    monkeypatch.setattr(smartrecruiters, "fetch_posting_detail", lambda cid, i: fetched.append(i) or {
        "postingUrl": "https://jobs.smartrecruiters.com/Acme/keep",
        "jobAd": {"sections": {"jobDescription": {"title": "Job", "text": "<p>python</p>"}}}})
    jobs = company_boards.fetch_smartrecruiters_board("Acme")
    assert fetched == ["keep"] and [j["source_job_id"] for j in jobs] == ["keep"]
    assert "python" in jobs[0]["jd_raw_text"] and jobs[0]["apply_url"].endswith("/keep")
    assert jobs[0]["title"] == "Python Backend Engineer"  # list fields survive the detail merge


def test_smartrecruiters_board_skips_postings_whose_detail_fails(monkeypatch):
    listing = [{"id": "a", "name": "ML Engineer", "location": {"city": "Pune", "country": "in", "fullLocation": "Pune, , India"},
                "releasedDate": iso_days_ago(1)}]
    monkeypatch.setattr(smartrecruiters, "fetch_company_postings", lambda cid: listing)
    monkeypatch.setattr(smartrecruiters, "fetch_posting_detail", lambda cid, i: None)
    assert company_boards.fetch_smartrecruiters_board("Acme") == []


def test_board_list_can_be_extended_from_settings(monkeypatch):
    monkeypatch.setattr(settings, "extra_lever_boards", "foo, bar")
    assert company_boards._slugs(["paytm"], settings.extra_lever_boards) == ["paytm", "foo", "bar"]
    assert company_boards._slugs(["paytm", "foo"], "foo") == ["paytm", "foo"]  # no duplicates


def _fake_response(status, payload=None):
    import httpx
    return httpx.Response(status, json=payload or {}, request=httpx.Request("GET", "https://x.test"))


def test_adzuna_bad_credentials_raise_instead_of_returning_no_jobs(monkeypatch):
    import pytest
    from app.ingestion import adzuna
    from app.ingestion.common import SourceAuthError

    monkeypatch.setattr(settings, "adzuna_app_id", "id")
    monkeypatch.setattr(settings, "adzuna_app_key", "key")
    calls = []
    monkeypatch.setattr(adzuna.httpx, "get", lambda *a, **k: calls.append(1) or _fake_response(401))
    with pytest.raises(SourceAuthError, match="ADZUNA_APP_ID"):
        adzuna.fetch_jobs(["python developer", "ai engineer"])
    assert len(calls) == 1  # gave up at once, did not retry every search term


def test_adzuna_other_http_errors_only_skip_that_search(monkeypatch):
    from app.ingestion import adzuna

    monkeypatch.setattr(settings, "adzuna_app_id", "id")
    monkeypatch.setattr(settings, "adzuna_app_key", "key")
    monkeypatch.setattr(adzuna.httpx, "get", lambda *a, **k: _fake_response(429))
    assert adzuna.fetch_jobs(["python developer"]) == []


def test_adzuna_normalization_and_dedup(monkeypatch):
    from app.ingestion import adzuna

    raw = {"id": 42, "redirect_url": "https://adzuna.in/land/ad/42", "title": "AI Engineer",
           "company": {"display_name": "Acme"}, "location": {"display_name": "Pune, Maharashtra"},
           "description": "Python and LLMs", "created": "2026-11-12T08:00:00Z"}
    monkeypatch.setattr(settings, "adzuna_app_id", "id")
    monkeypatch.setattr(settings, "adzuna_app_key", "key")
    monkeypatch.setattr(adzuna.httpx, "get", lambda *a, **k: _fake_response(200, {"results": [raw]}))
    jobs = adzuna.fetch_jobs(["a", "b"], pages=1)  # same job returned for both terms
    assert len(jobs) == 1
    assert jobs[0]["source"] == SourcePlatform.adzuna and jobs[0]["company"] == "Acme"
    assert jobs[0]["posted_at"].tzinfo is not None and not jobs[0]["remote"]


def test_jooble_bad_key_raises(monkeypatch):
    import pytest
    from app.ingestion import jooble
    from app.ingestion.common import SourceAuthError

    monkeypatch.setattr(settings, "jooble_api_key", "bad")
    monkeypatch.setattr(jooble.httpx, "post", lambda *a, **k: _fake_response(403))
    with pytest.raises(SourceAuthError, match="JOOBLE_API_KEY"):
        jooble.fetch_jobs(["python developer"])


def test_search_terms_come_from_env_or_fall_back_to_the_built_in_list(monkeypatch):
    from app.ingestion import adzuna

    monkeypatch.setattr(settings, "search_terms", "")
    assert adzuna.configured_terms() == adzuna.DEFAULT_SEARCH_TERMS
    monkeypatch.setattr(settings, "search_terms", " rust developer , ,llm engineer ")
    assert adzuna.configured_terms() == ["rust developer", "llm engineer"]

    seen = []
    monkeypatch.setattr(settings, "adzuna_app_id", "id")
    monkeypatch.setattr(settings, "adzuna_app_key", "key")
    monkeypatch.setattr(adzuna, "search_jobs", lambda q, **k: seen.append(q) or [])
    adzuna.fetch_jobs()
    assert seen == ["rust developer", "llm engineer"]
