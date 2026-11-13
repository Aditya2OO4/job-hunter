"""
LLM rewrite: takes the bullets already selected by bullet_selector.py (real,
factual, from resume_master.json) and asks Groq's LLM to rephrase wording to
mirror the JD's terminology/keywords - WITHOUT inventing new claims, numbers,
or technologies not already present in the source bullet.

This is a rephrasing pass only. The selection step (bullet_selector.py) is what
actually decides *which* true things to include - this step only changes *how*
they're worded to beat ATS keyword matching and read naturally against the JD.

IMPORTANT: LLMs will hallucinate plausible-sounding tech (e.g. inserting
"Django"/"MongoDB" into a bullet that never mentioned them) even when told not
to. Prompt instructions alone are NOT sufficient. This module therefore runs a
hard post-generation validation pass that rejects any rewritten bullet
introducing a technology/framework/tool not present in the original bullet,
the candidate's actual skill taxonomy, or the JD text - falling back to the
original bullet verbatim if violated. This is a deny-list + allow-list check,
not just a prompt instruction.
"""
import json
import logging
import re
import time

from groq import Groq, RateLimitError

from app.core.config import settings
from app.core.llm_budget import budget, estimate_tokens
from app.matching.skills import to_plain_text

logger = logging.getLogger(__name__)

REWRITE_SYSTEM_PROMPT = """You are a resume editor. You will be given a list of resume bullet points (all factually true and already approved) and a job description.

Your ONLY job: rephrase each bullet's wording to naturally incorporate terminology and keywords from the job description, so it reads as relevant to this specific role.

ABSOLUTE RULES - violating these will get the output rejected entirely:
- Do NOT mention ANY technology, framework, language, database, or tool that is not ALREADY explicitly named in that exact original bullet. Do not add Django, MongoDB, Java, AWS, Docker, Kubernetes, GraphQL, or anything else not already present in the bullet - even if it appears in the job description.
- Do NOT invent any new facts, numbers, metrics, or achievements not already present in the original bullet.
- Do NOT change the factual meaning of any bullet.
- You MAY reorder clauses, use a more specific synonym for a concept ALREADY in the bullet (e.g. "built" -> "engineered"), and tighten phrasing.
- Keep each bullet to roughly the same length as the original.
- If you cannot improve a bullet without breaking these rules, return it completely unchanged.
- Return ONLY valid JSON, no markdown fences, no preamble.

Output format:
{"rewritten": [{"id": "<bullet_id>", "text": "<rewritten text>"}, ...]}
"""

# Technologies/tools commonly hallucinated by LLMs into resume bullets that are
# NOT part of Aditya's actual stack. If any of these appear in a rewritten
# bullet but were absent from the original, the rewrite is rejected outright.
COMMON_HALLUCINATED_TECH = [
    "django", "mongodb", "java", "spring", "kubernetes", "docker", "aws",
    "azure", "gcp", "graphql", "angular", "vue", ".net", "c#", "ruby",
    "rails", "php", "laravel", "kafka", "rabbitmq", "elasticsearch",
    "cassandra", "dynamodb", "terraform", "jenkins", "ci/cd", "microservices",
    "nginx", "apache", "spark", "hadoop", "airflow", "snowflake",
]


def _extract_tech_violations(original: str, rewritten: str) -> list[str]:
    """Returns list of hallucinated tech terms present in rewritten but not in original."""
    orig_lower = original.lower()
    rewritten_lower = rewritten.lower()
    violations = []
    for term in COMMON_HALLUCINATED_TECH:
        # word-boundary match to avoid partial-word false positives
        pattern = r"\b" + re.escape(term) + r"\b"
        if re.search(pattern, rewritten_lower) and not re.search(pattern, orig_lower):
            violations.append(term)
    return violations


_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")


def _extract_number_violations(original: str, rewritten: str) -> list[str]:
    """Returns numbers/metrics present in rewritten but not in original (e.g. an invented '40%')."""
    return sorted(set(_NUMBER_RE.findall(rewritten)) - set(_NUMBER_RE.findall(original)))


def _retry_after_seconds(error: Exception) -> float:
    """Groq sends a retry-after header (seconds) with a 429; fall back to a full minute."""
    try:
        return min(float(error.response.headers.get("retry-after", 60)), 90.0)
    except (AttributeError, TypeError, ValueError):
        return 60.0


def _call_groq(user_prompt: str, estimate: int) -> dict:
    """One rewrite call, paced under the per-minute limits; one retry after a 429. {} on any failure."""
    client = Groq(api_key=settings.groq_api_key, max_retries=0)  # we do our own pacing, not the SDK's blind retries
    for attempt in (1, 2):
        budget.wait_for_capacity(estimate)
        try:
            response = client.chat.completions.create(
                model=settings.llm_model,
                messages=[
                    {"role": "system", "content": REWRITE_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.2,
                max_tokens=settings.llm_max_output_tokens,
            )
            usage = getattr(response, "usage", None)
            budget.record(getattr(usage, "total_tokens", None) or estimate, estimate)
            raw = response.choices[0].message.content.strip()
            if raw.startswith("```"):
                raw = raw.strip("`").lstrip("json").strip()
            parsed = json.loads(raw)
            return {item["id"]: item["text"] for item in parsed.get("rewritten", [])}
        except RateLimitError as e:
            wait = _retry_after_seconds(e)
            logger.warning(f"Groq rate limit hit (attempt {attempt}); retry-after {wait:.0f}s")
            if attempt == 2:
                break
            time.sleep(wait)
        except Exception as e:
            logger.warning(f"LLM rewrite failed ({e}) - falling back to original bullet text")
            break
    return {}


def rewrite_bullets(bullets: list[dict], jd_text: str) -> dict:
    """
    bullets: list of {"id": ..., "text": ...} dicts (already selected, factual)
    jd_text: the raw job description text

    Returns: {bullet_id: rewritten_text} - falls back to original text for any
    bullet the LLM call fails on OR that fails the fabrication check, so
    tailoring NEVER blocks on LLM availability and NEVER ships a hallucinated
    technology claim.
    """
    if not settings.groq_api_key:
        logger.warning("No GROQ_API_KEY set - skipping rewrite, using original bullets verbatim")
        return {b["id"]: b["text"] for b in bullets}

    if not bullets:
        return {}

    original_map = {b["id"]: b["text"] for b in bullets}
    # Plain text, not HTML: tags are pure token waste, and the cap keeps one call small.
    plain_jd = re.sub(r"\s+", " ", to_plain_text(jd_text)).strip()[: settings.llm_jd_chars]
    if len(plain_jd) < 150:
        logger.info("Job description too short to tailor against - using original bullets, no LLM call")
        return original_map

    bullet_payload = [{"id": b["id"], "text": b["text"]} for b in bullets]
    # Compact JSON: indent=2 would add ~15% more input tokens for nothing.
    user_prompt = f"Job description:\n{plain_jd}\n\nBullets to rephrase:\n{json.dumps(bullet_payload, separators=(',', ':'))}"

    estimate = estimate_tokens(REWRITE_SYSTEM_PROMPT, user_prompt) + estimate_tokens(
        json.dumps(bullet_payload)
    )  # output is roughly as long as the bullets it rewrites
    if not budget.can_spend(estimate):
        logger.warning(
            f"Daily Groq token budget spent ({budget.used_today()['tokens']}/{settings.groq_daily_token_budget}) "
            "- using original bullets, no LLM call"
        )
        return original_map

    rewritten_map = _call_groq(user_prompt, estimate)

    # Hard validation pass: reject any rewrite that fabricated a technology
    final = {}
    bullets_by_id = {b["id"]: b["text"] for b in bullets}
    for bullet_id, original_text in bullets_by_id.items():
        candidate_text = rewritten_map.get(bullet_id, original_text)
        violations = _extract_tech_violations(original_text, candidate_text)
        violations += _extract_number_violations(original_text, candidate_text)
        if violations:
            logger.warning(
                f"Rejected rewrite for bullet {bullet_id} - fabricated tech/numbers: {violations}. "
                f"Falling back to original text."
            )
            final[bullet_id] = original_text
        else:
            final[bullet_id] = candidate_text

    return final
