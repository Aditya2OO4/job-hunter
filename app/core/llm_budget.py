"""
Token budget for the Groq free tier.

Three limits can stop a run: requests/minute, tokens/minute, and tokens/day. This keeps
the app under all three itself instead of finding out from a 429:

- a sliding 60-second window delays a call until it fits under the per-minute limits;
- a per-day counter (a small JSON file, so it survives restarts and works without
  Redis) refuses calls once the daily budget is spent - the caller then falls back to
  the original resume bullets, so tailoring never blocks on the LLM;
- real usage from Groq's response replaces the estimate once a call finishes.

The limits come from settings (GROQ_TPM_LIMIT etc.) - check your own at
console.groq.com/settings/limits and override them in .env.
"""
import json
import logging
import threading
import time
from collections import deque
from datetime import date
from pathlib import Path

from app.core.config import settings

logger = logging.getLogger(__name__)

CHARS_PER_TOKEN = 3.2  # deliberately pessimistic; English averages ~4


def estimate_tokens(*texts: str) -> int:
    return int(sum(len(t) for t in texts) / CHARS_PER_TOKEN) + 1


class LLMBudget:
    def __init__(self, path: str | None = None):
        self.path = Path(path or settings.llm_usage_path)
        self._window: deque[tuple[float, int]] = deque()  # (monotonic time, tokens) of calls in the last 60s
        self._lock = threading.Lock()

    # --- daily counter ---
    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("date") == date.today().isoformat():
                return data
        except (OSError, ValueError):
            pass
        return {"date": date.today().isoformat(), "tokens": 0, "requests": 0}

    def _write(self, data: dict) -> None:
        try:
            self.path.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            logger.warning("could not write LLM usage file; daily budget will not persist")

    def used_today(self) -> dict:
        return self._read()

    def remaining_today(self) -> int:
        return max(0, settings.groq_daily_token_budget - self._read()["tokens"])

    def can_spend(self, estimated_tokens: int) -> bool:
        return estimated_tokens <= self.remaining_today()

    # --- per-minute pacing ---
    def wait_for_capacity(self, estimated_tokens: int, sleep=time.sleep, clock=time.monotonic) -> float:
        """Block until a call of this size fits the per-minute limits. Returns seconds waited."""
        waited = 0.0
        while True:
            with self._lock:
                now = clock()
                while self._window and now - self._window[0][0] >= 60:
                    self._window.popleft()
                tokens_in_window = sum(t for _, t in self._window)
                fits = (
                    tokens_in_window + estimated_tokens <= settings.groq_tpm_limit
                    and len(self._window) < settings.groq_rpm_limit
                )
                if fits or not self._window:  # an empty window always admits the call
                    self._window.append((now, estimated_tokens))
                    return waited
                pause = 60 - (now - self._window[0][0]) + 0.5
            logger.info(f"Groq pacing: waiting {pause:.0f}s to stay under the per-minute limit")
            sleep(pause)
            waited += pause

    def record(self, actual_tokens: int, estimated_tokens: int = 0) -> None:
        """Count a finished call against today's budget and correct the window's estimate."""
        with self._lock:
            for i in range(len(self._window) - 1, -1, -1):
                ts, tokens = self._window[i]
                if tokens == estimated_tokens:
                    self._window[i] = (ts, actual_tokens)
                    break
        data = self._read()
        data["tokens"] += actual_tokens
        data["requests"] += 1
        self._write(data)


budget = LLMBudget()
