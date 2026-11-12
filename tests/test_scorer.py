from app.matching.scorer import score_job, text_similarity, extract_skill_hits, _flatten_skills, load_resume_master


def test_short_snippet_scores_and_gate_matches_score():
    r = score_job("We need a Python developer with FastAPI, PostgreSQL and Docker experience.")
    assert r["matched_skills"]
    assert r["passes_threshold"] is (r["score"] >= 0.5)


def test_full_jd_needs_more_skill_hits_than_snippet():
    skills = "Python FastAPI PostgreSQL"
    short = score_job(f"Looking for {skills}.")
    long_jd = score_job(f"Looking for {skills}. " + ("We value teamwork and ownership. " * 60))
    assert long_jd["skill_match_ratio"] < short["skill_match_ratio"]


def test_whole_word_matching():
    known = _flatten_skills(load_resume_master()["skill_taxonomy"])
    assert "git" not in extract_skill_hits("digital marketing", known)["matched_skills"]


def test_text_similarity_bounds_and_empty():
    bullets = ["Built FastAPI services for resume parsing", "Fine-tuned BERT for NER"]
    assert 0.0 <= text_similarity("FastAPI resume parsing service", bullets) <= 1.0
    assert text_similarity("", bullets) == 0.0
    assert text_similarity("the and of", bullets) == 0.0  # stopwords only -> empty vocab
    assert text_similarity("FastAPI resume parsing", bullets) > text_similarity("gardening and cooking", bullets)
