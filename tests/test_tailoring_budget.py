from app.core.config import settings
from app.models.job import ApplyType, Application, ApplicationStatus, JobPosting, SourcePlatform
from app.tailoring import orchestrator as tailoring
from app.tailoring.bullet_selector import _bullet_relevance, _norm, select_bullets_for_job

SKILLS = ["fastapi", "celery", "redis"]


def _job(db):
    job = JobPosting(
        source=SourcePlatform.adzuna, source_job_id="1", apply_url="u", apply_type=ApplyType.link_only,
        title="Backend Engineer", company="Acme", location="Pune", jd_raw_text="x" * 500,
        match_score=0.8, match_breakdown={"matched_skills": SKILLS},
    )
    db.add(job)
    db.commit()
    db.add(Application(job_posting_id=job.id, status=ApplicationStatus.matched))
    db.commit()
    return job


def test_only_the_most_relevant_bullets_go_to_the_llm(db, monkeypatch):
    sent = []
    monkeypatch.setattr(tailoring, "rewrite_bullets",
                        lambda bullets, jd: sent.extend(bullets) or {b["id"]: "REWORDED" for b in bullets})
    monkeypatch.setattr(tailoring, "generate_resume_pdf", lambda sections, mapping, **kw: "x.pdf")
    monkeypatch.setattr(settings, "llm_max_bullets", 5)

    version = tailoring.tailor_for_job(db, _job(db))

    assert len(sent) == 5
    assert len(version.selected_bullet_ids) > 5
    assert list(version.rewritten_content.values()).count("REWORDED") == 5   # the rest keep the original wording
    assert set(version.rewritten_content) == set(version.selected_bullet_ids)  # every bullet is still recorded

    wanted = {_norm(s) for s in SKILLS}
    everything = [b for sec in select_bullets_for_job(SKILLS).values() for e in sec for b in e["bullets"]]
    sent_ids = {b["id"] for b in sent}
    rel = lambda b: _bullet_relevance(b, wanted)
    assert min(rel(b) for b in everything if b["id"] in sent_ids) >= max(rel(b) for b in everything if b["id"] not in sent_ids)


def test_real_call_stays_inside_the_per_minute_limit():
    """The default settings must let one worst-case call through a free-tier window (see llm_budget)."""
    from app.core.llm_budget import estimate_tokens
    from app.tailoring.llm_rewriter import REWRITE_SYSTEM_PROMPT

    bullets = [b for sec in select_bullets_for_job(SKILLS).values() for e in sec for b in e["bullets"]][: settings.llm_max_bullets]
    payload = str([{"id": b["id"], "text": b["text"]} for b in bullets])
    call = estimate_tokens(REWRITE_SYSTEM_PROMPT) + estimate_tokens("x" * settings.llm_jd_chars) + 2 * estimate_tokens(payload)
    assert call < settings.groq_tpm_limit            # one call fits a minute's allowance
    assert 15 * call < settings.groq_daily_token_budget  # a full run of 15 fits the day's budget
