import json

from app.core.config import settings
from app.core.llm_budget import LLMBudget, estimate_tokens
from app.tailoring import llm_rewriter

BULLETS = [{"id": "b1", "text": "Built FastAPI services for resume parsing"}, {"id": "b2", "text": "Fine-tuned BERT for NER"}]
LONG_JD = "We are hiring a Python backend engineer to build FastAPI services and NLP pipelines. " * 5


class FakeClock:
    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def test_daily_budget_counts_real_usage_and_refuses_when_spent(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "groq_daily_token_budget", 5000)
    b = LLMBudget(str(tmp_path / "usage.json"))
    assert b.can_spend(3000) and b.remaining_today() == 5000
    b.record(3000)
    assert b.remaining_today() == 2000 and not b.can_spend(2500) and b.can_spend(2000)
    assert json.loads((tmp_path / "usage.json").read_text())["requests"] == 1


def test_daily_counter_resets_on_a_new_day(tmp_path):
    path = tmp_path / "usage.json"
    path.write_text(json.dumps({"date": "2000-01-01", "tokens": 99999, "requests": 9}))
    assert LLMBudget(str(path)).used_today()["tokens"] == 0


def test_pacing_waits_for_the_per_minute_token_window(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "groq_tpm_limit", 1000)
    monkeypatch.setattr(settings, "groq_rpm_limit", 30)
    b, t = LLMBudget(str(tmp_path / "u.json")), FakeClock()
    assert b.wait_for_capacity(600, sleep=t.sleep, clock=t.clock) == 0   # first call goes straight through
    waited = b.wait_for_capacity(600, sleep=t.sleep, clock=t.clock)      # would be 1200 tokens in 60s
    assert waited >= 59 and len(t.slept) == 1


def test_pacing_respects_requests_per_minute(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "groq_tpm_limit", 10**9)
    monkeypatch.setattr(settings, "groq_rpm_limit", 2)
    b, t = LLMBudget(str(tmp_path / "u.json")), FakeClock()
    b.wait_for_capacity(10, sleep=t.sleep, clock=t.clock)
    b.wait_for_capacity(10, sleep=t.sleep, clock=t.clock)
    assert not t.slept
    assert b.wait_for_capacity(10, sleep=t.sleep, clock=t.clock) > 0


def test_one_oversized_call_is_still_admitted_when_the_window_is_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "groq_tpm_limit", 100)
    b, t = LLMBudget(str(tmp_path / "u.json")), FakeClock()
    assert b.wait_for_capacity(5000, sleep=t.sleep, clock=t.clock) == 0


def test_estimate_is_pessimistic():
    assert estimate_tokens("x" * 320) == 101


def _arm(monkeypatch, tmp_path, daily=80000):
    monkeypatch.setattr(settings, "groq_api_key", "test-key")
    monkeypatch.setattr(settings, "groq_daily_token_budget", daily)
    monkeypatch.setattr(llm_rewriter, "budget", LLMBudget(str(tmp_path / "u.json")))
    calls = []
    monkeypatch.setattr(llm_rewriter, "_call_groq", lambda prompt, est: calls.append(prompt) or {})
    return calls


def test_no_llm_call_once_the_daily_budget_is_spent(tmp_path, monkeypatch):
    calls = _arm(monkeypatch, tmp_path, daily=10)
    assert llm_rewriter.rewrite_bullets(BULLETS, LONG_JD) == {b["id"]: b["text"] for b in BULLETS}
    assert calls == []


def test_no_llm_call_for_a_jd_too_short_to_tailor_against(tmp_path, monkeypatch):
    calls = _arm(monkeypatch, tmp_path)
    assert llm_rewriter.rewrite_bullets(BULLETS, "Python dev") == {b["id"]: b["text"] for b in BULLETS}
    assert calls == []


def test_prompt_is_html_free_and_capped(tmp_path, monkeypatch):
    calls = _arm(monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "llm_jd_chars", 300)
    llm_rewriter.rewrite_bullets(BULLETS, "<p>" + "Python <b>FastAPI</b> engineer. " * 100 + "</p>")
    jd_part = calls[0].split("\n\nBullets to rephrase:")[0]
    assert "<" not in jd_part and len(jd_part) <= len("Job description:\n") + 300


def test_a_fabricated_technology_in_a_rewrite_is_still_rejected(tmp_path, monkeypatch):
    _arm(monkeypatch, tmp_path)
    monkeypatch.setattr(llm_rewriter, "_call_groq", lambda p, e: {"b1": "Built Django services on AWS", "b2": "Engineered BERT NER"})
    out = llm_rewriter.rewrite_bullets(BULLETS, LONG_JD)
    assert out["b1"] == BULLETS[0]["text"]          # Django/AWS invented -> original kept
    assert out["b2"] == "Engineered BERT NER"       # honest rewording accepted


def test_retry_after_header_is_honoured_and_capped():
    class Err(Exception):
        class response:
            headers = {"retry-after": "7"}

    assert llm_rewriter._retry_after_seconds(Err()) == 7.0
    Err.response.headers = {"retry-after": "9999"}
    assert llm_rewriter._retry_after_seconds(Err()) == 90.0
    assert llm_rewriter._retry_after_seconds(ValueError()) == 60.0


# --- rewrite quality guards (a live gpt-oss-120b run appended "supporting post-training inference") ---

JD_WORDS = "Post-training of open-weight models, deployment, inference and evaluation pipelines. " * 3


def test_a_rewrite_that_appends_a_clause_is_rejected_but_a_plain_swap_is_kept(tmp_path, monkeypatch):
    _arm(monkeypatch, tmp_path)
    monkeypatch.setattr(llm_rewriter, "_call_groq", lambda p, e: {
        "b1": "Built FastAPI services for resume parsing, supporting reliable post-training inference",
        "b2": "Engineered BERT for NER",
    })
    out = llm_rewriter.rewrite_bullets(BULLETS, JD_WORDS + LONG_JD)
    assert out["b1"] == BULLETS[0]["text"]      # grew by a clause -> original kept
    assert out["b2"] == "Engineered BERT for NER"


def test_stuffing_job_description_vocabulary_is_rejected_even_at_the_same_length(tmp_path, monkeypatch):
    _arm(monkeypatch, tmp_path)
    original = [{"id": "x", "text": "Built search over documents using BERT embeddings"}]
    monkeypatch.setattr(llm_rewriter, "_call_groq", lambda p, e: {"x": "Built training deployment inference using BERT embeddings"})
    assert llm_rewriter.rewrite_bullets(original, JD_WORDS)["x"] == original[0]["text"]


def test_one_or_two_job_description_words_swapped_in_is_fine(tmp_path, monkeypatch):
    _arm(monkeypatch, tmp_path)
    original = [{"id": "x", "text": "Built search over documents using BERT embeddings"}]
    monkeypatch.setattr(llm_rewriter, "_call_groq", lambda p, e: {"x": "Built inference over documents using BERT embeddings"})
    assert llm_rewriter.rewrite_bullets(original, JD_WORDS)["x"] == "Built inference over documents using BERT embeddings"


def test_odd_unicode_from_the_model_is_normalised_for_the_pdf(tmp_path, monkeypatch):
    _arm(monkeypatch, tmp_path)
    original = [{"id": "x", "text": "Benchmarked self-hosted Mistral 7B against hosted inference"}]
    monkeypatch.setattr(llm_rewriter, "_call_groq", lambda p, e: {"x": "Benchmarked self‑hosted Mistral 7B against hosted inference"})
    assert llm_rewriter.rewrite_bullets(original, LONG_JD)["x"] == "Benchmarked self-hosted Mistral 7B against hosted inference"


# --- the Groq call itself, with a fake client (no network, no tokens) ---

class _FakeGroq:
    """Stands in for groq.Groq: records the request and replies with scripted behaviour."""
    last_kwargs = None
    behaviour = None  # callable(kwargs) -> response, or raises

    def __init__(self, **kw):
        self.chat = type("C", (), {"completions": type("X", (), {"create": staticmethod(self._create)})()})()

    @staticmethod
    def _create(**kwargs):
        _FakeGroq.last_kwargs = kwargs
        return _FakeGroq.behaviour(kwargs)


def _reply(content, finish="stop", tokens=1234):
    from types import SimpleNamespace as NS
    return NS(choices=[NS(message=NS(content=content), finish_reason=finish)], usage=NS(total_tokens=tokens))


def _arm_fake(monkeypatch, tmp_path, model):
    monkeypatch.setattr(settings, "llm_model", model)
    monkeypatch.setattr(settings, "groq_api_key", "k")
    monkeypatch.setattr(llm_rewriter, "Groq", _FakeGroq)
    b = LLMBudget(str(tmp_path / "u.json"))
    monkeypatch.setattr(llm_rewriter, "budget", b)
    return b


def test_gpt_oss_models_get_low_reasoning_effort_and_real_usage_is_recorded(tmp_path, monkeypatch):
    b = _arm_fake(monkeypatch, tmp_path, "openai/gpt-oss-120b")
    _FakeGroq.behaviour = lambda kw: _reply('{"rewritten": [{"id": "b1", "text": "Engineered FastAPI services"}]}')
    assert llm_rewriter._call_groq("prompt", 500) == {"b1": "Engineered FastAPI services"}
    assert _FakeGroq.last_kwargs["extra_body"] == {"reasoning_effort": "low"}
    assert _FakeGroq.last_kwargs["model"] == "openai/gpt-oss-120b"
    assert b.used_today()["tokens"] == 1234   # Groq's own count, not our estimate


def test_other_models_get_no_reasoning_option(tmp_path, monkeypatch):
    _arm_fake(monkeypatch, tmp_path, "qwen/qwen3.8-27b")
    _FakeGroq.behaviour = lambda kw: _reply('{"rewritten": []}')
    llm_rewriter._call_groq("prompt", 500)
    assert "extra_body" not in _FakeGroq.last_kwargs


def test_a_shut_down_model_fails_loudly_instead_of_quietly(tmp_path, monkeypatch, caplog):
    import httpx
    from groq import NotFoundError

    _arm_fake(monkeypatch, tmp_path, "llama-3.3-70b-versatile")

    def gone(kw):
        raise NotFoundError("model_not_found", response=httpx.Response(404, request=httpx.Request("POST", "http://x")), body=None)

    _FakeGroq.behaviour = gone
    with caplog.at_level("ERROR"):
        assert llm_rewriter._call_groq("prompt", 500) == {}
    assert "llama-3.3-70b-versatile" in caplog.text and "LLM_MODEL" in caplog.text and "shut down" in caplog.text


def test_a_reply_cut_off_before_any_text_is_reported_not_crashed(tmp_path, monkeypatch, caplog):
    _arm_fake(monkeypatch, tmp_path, "openai/gpt-oss-120b")
    _FakeGroq.behaviour = lambda kw: _reply(None, finish="length")
    with caplog.at_level("WARNING"):
        assert llm_rewriter._call_groq("prompt", 500) == {}
    assert "finish_reason=length" in caplog.text and "LLM_MAX_OUTPUT_TOKENS" in caplog.text
