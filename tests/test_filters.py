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


# --- role families: AI / AIML / AI engineer / Python dev / backend / FDE ------------------------

def role(title, jd=""):
    return check_fit(job(title=title, jd_raw_text=jd, posted_at=NOW - timedelta(days=2)), NOW)


@pytest.mark.parametrize("title", [
    "AI Engineer", "Machine Learning Engineer", "ML Engineer", "AI/ML Intern", "Applied AI Engineer",
    "LLM Engineer", "Generative AI Developer", "GenAI Engineer", "NLP Engineer", "Data Scientist",
    "Python Developer", "Python Backend Engineer", "Backend Engineer", "Back-end Developer",
    "Software Engineer, Backend", "Forward Deployed Engineer", "Forward-Deployed AI Engineer", "FDE",
    "Research Engineer, Reinforcement Learning", "MLOps Engineer", "Agentic AI Developer",
])
def test_target_roles_pass_on_title_alone(title):
    assert role(title)[0], title


@pytest.mark.parametrize("title", [
    "Engineer II - DBA Engineer", "Mobile Engineer - ElevenMusic", "Android Developer", "iOS Engineer",
    "Frontend Engineer", "Life Sciences Research Expert (Python)", "AI Trainer", "AI Tutor",
    "PhysioNet Competitor", "Competitive Data Scientist (Kaggle)", "Technical Support Engineer",
    "Security Engineer", "DevOps Engineer", "Site Reliability Engineer", "Account Executive",
    "Product Marketing Manager", "Finance and Strategy Data Analyst", "Business Systems Analyst",
])
def test_other_specialities_and_gig_listings_are_rejected(title):
    ok, reason = role(title)
    assert not ok and reason.startswith(("Title", "Generic")), (title, reason)


def test_whole_words_only_so_ai_does_not_match_inside_other_words():
    assert not role("Retail Store Manager")[0]
    assert not role("Chair Maintenance Technician")[0]


def test_generic_titles_need_the_description_to_point_at_your_field():
    python_jd = "You will build backend services in Python and Django and design REST APIs for our platform."
    assert role("Software Engineer", python_jd)[0]
    assert role("Solutions Engineer", "Work with customers to deploy LLM and machine learning pipelines in production.")[0]
    ok, reason = role("Software Engineer", "Maintain our Salesforce CRM, write marketing copy and run campaigns for the sales team.")
    assert not ok and reason.startswith("Generic title")
    assert role("Product Management Intern", "Own the roadmap, talk to customers, write specs and run user research sessions.")[0] is False


def test_one_stray_keyword_does_not_make_a_generic_title_yours():
    ok, reason = role("Software Engineer", "Build pixel-perfect React interfaces that call our REST API. Care deeply about design systems.")
    assert not ok and reason.startswith("Generic title")
    assert role("Software Engineer", "Build services in Python that expose a REST API to our web clients.")[0]


def test_full_stack_and_design_engineer_titles_are_not_your_field_unless_they_say_so():
    jd = "Build React interfaces and Node services backed by a REST API. Own features end to end across the stack."
    assert not role("Full-Stack Engineer", jd)[0]
    assert not role("Design Engineer", "Python backend and machine learning tooling for designers.")[0]
    assert role("Full Stack Python Developer", jd)[0]


def test_generic_title_with_no_description_yet_gets_the_benefit_of_the_doubt():
    # board listings are filtered before their descriptions are downloaded
    assert role("Software Engineer", "")[0]
    assert role("Software Engineer", "d")[0]


def test_degree_gate_drops_masters_or_phd_only_jobs_but_not_either_or():
    ok, reason = role("ML Engineer", "Requirements:\n- MSc. or PhD in a quantitative field\n- Python")
    assert not ok and reason.startswith("Requires a")
    assert not role("Research Engineer, ML", "Requirements:\n- PhD in machine learning")[0]
    assert role("ML Engineer", "Requirements:\n- Bachelor's or Master's degree in CS\n- Python")[0]
    assert role("ML Engineer", "Requirements:\n- Python\nNice to have:\n- Master's degree")[0]


@pytest.mark.parametrize("title", [
    "Test Analyst - AI Assurance", "AI Testing Engineer", "Business Analyst (AI)", "Python Test Engineer",
])
def test_qa_and_analyst_roles_are_off_topic_even_with_ai_or_python_in_the_title(title):
    ok, reason = check_fit(job(title=title, posted_at=None))
    assert not ok and reason.startswith("Title is off-topic")


@pytest.mark.parametrize("title", ["AI Engineer", "Python Developer", "Machine Learning Engineer", "Forward Deployed Engineer"])
def test_target_titles_still_pass_the_off_topic_check(title):
    assert check_fit(job(title=title, posted_at=None))[0]
