import pytest

from app.core.config import settings
from app.ingestion.dedup import make_dedup_key
from app.ingestion.orchestrator import dedupe_batch
from app.matching.filters import check_fit, required_years


def test_dedup_key_ignores_case_punctuation_suffixes():
    a = make_dedup_key("Acme Technologies Pvt. Ltd.", "Python Developer (Remote)")
    b = make_dedup_key("ACME", "python  developer")
    assert a == b and a is not None


def test_dedup_key_distinguishes_roles():
    assert make_dedup_key("Acme", "Python Developer") != make_dedup_key("Acme", "ML Engineer")


def test_dedup_key_none_for_unknown_company():
    assert make_dedup_key("Unknown", "Python Developer") is None
    assert make_dedup_key("", "Python Developer") is None


def test_dedupe_batch_drops_cross_source_repeat_but_keeps_unkeyed():
    jobs = [
        {"company": "Acme", "title": "Python Dev", "source_job_id": "1"},
        {"company": "ACME Inc", "title": "python dev", "source_job_id": "2"},
        {"company": "Unknown", "title": "Python Dev", "source_job_id": "3"},
        {"company": "Unknown", "title": "Python Dev", "source_job_id": "4"},
    ]
    assert [j["source_job_id"] for j in dedupe_batch(jobs)] == ["1", "3", "4"]


@pytest.mark.parametrize("text,expected", [
    ("3+ years of experience in Python", 3),
    ("2-4 years experience with FastAPI", 2),
    ("0-2 years of experience", 0),
    ("minimum 5 yrs experience", 5),
    ("Founded 10 years ago, we are a startup", None),
    ("Freshers welcome", None),
])
def test_required_years(text, expected):
    assert required_years(text) == expected


def _j(title, jd="", **kw):
    return {"title": title, "jd_raw_text": jd, "location": "Pune", **kw}


def test_fit_rejects_senior_title_but_not_substrings():
    ok, reason = check_fit(_j("Senior Python Engineer"))
    assert not ok and "senior" in reason
    assert check_fit(_j("Python Developer Intern"))[0]
    # 'head' / 'lead' must not match inside other words
    assert check_fit(_j("Ahead Labs Python Developer"))[0]
    assert check_fit(_j("Misleading Data Engineer"))[0]


def test_fit_rejects_too_many_years():
    ok, reason = check_fit(_j("Python Developer", "Requires 5+ years of experience"))
    assert not ok and "5+" in reason
    assert check_fit(_j("Python Developer", "1-3 years of experience"))[0]


def test_fit_location_filter(monkeypatch):
    monkeypatch.setattr(settings, "allowed_locations", "pune, bangalore")
    assert check_fit({"title": "Python Dev", "jd_raw_text": "", "location": "Pune, MH"})[0]
    assert not check_fit({"title": "Python Dev", "jd_raw_text": "", "location": "Delhi"})[0]
    assert check_fit({"title": "Python Dev", "jd_raw_text": "", "location": "Delhi", "remote": True})[0]
    assert not check_fit({"title": "Python Dev", "jd_raw_text": ""})[0]  # no location at all: can't confirm it is in range
