from datetime import datetime

import pytest

from app.matching import scorer, skills

STRONG_JD = """
Requirements:
- 0-2 years of experience building backend services with Python and FastAPI
- Working knowledge of PostgreSQL, Redis and Celery
- Familiar with Docker and Git

Nice to have:
- LangChain, RAG pipelines
"""


# --- skill extraction (ported from the analyzer taxonomy) ---------------------------------

def test_symbol_skills_match_where_the_analyzer_regex_could_not():
    found = skills.extract_skills("Strong C++ and C# skills required. Python/Django a plus.")
    assert "c++" in found and "c#" in found and "python" in found


def test_ambiguous_aliases_do_not_create_skills_from_plain_english():
    found = skills.extract_skills("What you will do: do great work. Send your CV. Plan C. R&D team. Let's go to market.")
    assert found == set()


def test_cased_language_names_count_in_a_skills_context():
    found = skills.extract_skills("Experience with Go, Rust and Python required.")
    assert {"go", "rust", "python"} <= found
    assert "go" not in skills.extract_skills("Experience selling. Go to market planning.")


def test_acronyms_only_count_in_capitals():
    assert {"machine learning", "llm"} <= skills.extract_skills("Strong ML and LLM background")
    assert "machine learning" not in skills.extract_skills("the html file")


def test_html_and_entity_escaped_html_are_read_as_text():
    assert "python" in skills.extract_skills("&lt;p&gt;We use &lt;b&gt;Python&lt;/b&gt;&lt;/p&gt;")


def test_parse_jd_splits_required_preferred_and_ignores_company_blurb():
    parsed = skills.parse_jd(
        "About us:\nWe chat on Slack all day.\n\nRequirements:\n- Python and FastAPI\n\nNice to have:\n- Docker, Kubernetes\n"
    )
    assert {"python", "fastapi"} <= parsed["required"]
    assert {"docker", "kubernetes"} <= parsed["preferred"]
    assert "slack" not in parsed["required"] | parsed["preferred"]


def test_parse_jd_without_headings_treats_everything_as_required():
    parsed = skills.parse_jd("Looking for a Python developer with FastAPI and Docker.")
    assert {"python", "fastapi", "docker"} <= parsed["required"] and not parsed["preferred"]


def test_a_bare_line_of_skills_is_content_not_a_section_heading():
    parsed = skills.parse_jd("python fastapi postgresql docker redis")
    assert {"python", "fastapi", "postgresql", "docker", "redis"} <= parsed["required"]
    assert "python" in skills.parse_jd("Python skills")["required"]


def test_parse_jd_inline_plus_marks_preferred():
    parsed = skills.parse_jd("Must know Python.\nExperience with Kubernetes is a plus.")
    assert "python" in parsed["required"] and "kubernetes" in parsed["preferred"]


def test_degree_requirement_detected_from_required_lines_only():
    assert skills.parse_jd("Requirements:\n- Bachelor's degree in CS")["degrees"] == {"bachelors"}
    assert skills.parse_jd("Nice to have:\n- Master's degree")["degrees"] == set()


# --- candidate profile ----------------------------------------------------------------------

def test_candidate_profile_has_resume_skills_and_respects_explicit_exclusions():
    cand = scorer.candidate_profile()
    assert {"python", "fastapi", "postgresql"} <= cand["skills"]
    for excluded in ("javascript", "java", "c++", "react"):
        assert excluded not in cand["skills"]
    assert "bachelors" in cand["degrees"]
    assert 0 < cand["years"] < 2


def test_resume_only_skills_are_registered_so_a_jd_asking_for_them_matches():
    assert "twilio" in scorer.score_job("We need Twilio, Python and FastAPI experience for voice agents.")["matched_skills"]


def test_total_experience_merges_overlaps_and_counts_months():
    today = datetime(2026, 11, 13)
    assert scorer.total_experience_years([{"duration": "Apr 2026 - Present"}], today) == 0.6
    overlapping = [{"duration": "Jan 2023 - Dec 2023"}, {"duration": "Jun 2023 - Mar 2024"}]
    assert scorer.total_experience_years(overlapping, today) == 1.2
    assert scorer.total_experience_years([{"duration": "n/a"}], today) == 0.0


# --- scoring --------------------------------------------------------------------------------

def test_strong_match_passes_and_reports_breakdown():
    r = scorer.score_job(STRONG_JD)
    assert r["passes_threshold"] and r["score"] >= 0.5
    assert {"python", "fastapi", "postgresql"} <= set(r["matched_skills"])
    assert r["experience_required_years"] == 0 and r["experience_score"] is None  # "0-2 years": minimum 0, no gap to score
    assert r["candidate_experience_years"] == scorer.candidate_profile()["years"]


def test_unrelated_job_scores_low():
    r = scorer.score_job("Account executive: cold calling, CRM, quota, negotiation, relationship building.")
    assert r["score"] < 0.2 and not r["passes_threshold"]


def test_one_word_snippet_cannot_be_a_perfect_match():
    r = scorer.score_job("Python developer needed")
    assert r["skill_match_ratio"] <= 0.25 and not r["passes_threshold"]


def test_experience_component_scales_with_years_asked():
    r = scorer.score_job("Requirements: 2 years of experience. Python, FastAPI, PostgreSQL, Docker, Redis.")
    assert r["experience_required_years"] == 2
    assert r["experience_score"] == pytest.approx(min(1.0, scorer.candidate_profile()["years"] / 2), abs=0.01)
    no_years = scorer.score_job("Requirements: Python, FastAPI, PostgreSQL, Docker, Redis.")
    assert no_years["experience_score"] is None
    assert no_years["score"] > r["score"]  # asking for more experience than the candidate has costs score


def test_masters_only_requirement_zeroes_education():
    r = scorer.score_job("Requirements:\n- Master's degree\n- Python, FastAPI, PostgreSQL, Docker")
    assert r["education_score"] == 0.0
    ok = scorer.score_job("Requirements:\n- Bachelor's degree\n- Python, FastAPI, PostgreSQL, Docker")
    assert ok["education_score"] == 1.0 and ok["score"] > r["score"]


def test_empty_jd_scores_zero():
    assert scorer.score_job("")["score"] == 0.0
