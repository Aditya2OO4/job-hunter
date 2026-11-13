from datetime import datetime, timedelta, timezone

import pytest

from app.core.config import settings
from app.matching.filters import age_in_days, check_fit, check_location, check_recent, is_priority_location

NOW = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc)


def job(**kw):
    base = {"title": "Python Developer", "jd_raw_text": "", "location": "Pune, India", "remote": False}
    base.update(kw)
    return base


def test_recency_window():
    assert check_recent(job(posted_at=NOW - timedelta(days=3)), NOW)[0]
    assert check_recent(job(posted_at=NOW - timedelta(days=14)), NOW)[0]
    ok, reason = check_recent(job(posted_at=NOW - timedelta(days=20)), NOW)
    assert not ok and reason.startswith("Posted 20 days ago")


def test_recency_handles_naive_datetimes_and_missing_dates():
    naive = (NOW - timedelta(days=30)).replace(tzinfo=None)
    assert not check_recent(job(posted_at=naive), NOW)[0]
    assert check_recent(job(posted_at=None), NOW)[0]  # undated postings are kept
    assert age_in_days(None) is None


def test_recency_follows_the_setting(monkeypatch):
    monkeypatch.setattr(settings, "max_job_age_days", 3)
    assert not check_recent(job(posted_at=NOW - timedelta(days=5)), NOW)[0]


@pytest.mark.parametrize("location", [
    "Pune", "Mumbai, Maharashtra", "Hyderabad, Telangana, India", "Bengaluru", "Bangalore, KA",
    "Gurugram, Haryana", "Navi Mumbai", "Remote - India office, Chennai", "India",
])
def test_onsite_and_hybrid_jobs_in_india_pass(location):
    assert check_location(job(location=location))[0]


@pytest.mark.parametrize("location", ["London, UK", "San Francisco, CA", "Berlin", "Toronto, Canada", "", None])
def test_onsite_jobs_outside_india_or_unknown_are_rejected(location):
    ok, reason = check_location(job(location=location))
    assert not ok and reason.startswith("Location")


@pytest.mark.parametrize("region", ["Worldwide", "Anywhere in the World", "", "APAC", "Europe, India", "Global"])
def test_remote_from_anywhere_passes(region):
    assert check_location(job(location="Remote", remote=True, remote_region=region))[0]


@pytest.mark.parametrize("region", ["USA", "United States", "Europe", "UK only", "LATAM, Canada"])
def test_remote_restricted_to_another_region_is_rejected(region):
    ok, reason = check_location(job(location="Remote", remote=True, remote_region=region))
    assert not ok and reason.startswith("Remote")


def test_remote_region_is_read_from_ats_location_text():
    assert check_location(job(location="Remote", remote=True))[0]
    assert check_location(job(location="Remote - India", remote=True))[0]
    assert not check_location(job(location="Remote - US", remote=True))[0]
    assert not check_location(job(location="Remote, Canada", remote=True))[0]


def test_remote_restriction_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(settings, "remote_worldwide_only", False)
    assert check_location(job(location="Remote - US", remote=True))[0]


def test_empty_allowed_locations_accepts_anywhere(monkeypatch):
    monkeypatch.setattr(settings, "allowed_locations", "")
    assert check_location(job(location="London"))[0]


def test_priority_locations():
    assert is_priority_location(job(location="Bengaluru, India"))
    assert is_priority_location(job(location="Pune"))
    assert not is_priority_location(job(location="Delhi"))


def test_check_fit_combines_everything_and_names_the_first_failure():
    assert check_fit(job(posted_at=NOW - timedelta(days=2)), NOW)[0]
    assert "excluded keyword" in check_fit(job(title="Lead Engineer"), NOW)[1]
    assert check_fit(job(posted_at=NOW - timedelta(days=40)), NOW)[1].startswith("Posted")
    assert check_fit(job(location="Paris"), NOW)[1].startswith("Location")
    assert check_fit(job(jd_raw_text="3+ years of experience"), NOW)[1].startswith("Requires")
    assert check_fit(job(jd_raw_text="0-2 years of experience"), NOW)[0]
