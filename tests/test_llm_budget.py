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
