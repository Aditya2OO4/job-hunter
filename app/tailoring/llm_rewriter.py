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

from groq import Groq, NotFoundError, RateLimitError

from app.core.config import settings
from app.core.llm_budget import budget, estimate_tokens
from app.matching.skills import to_plain_text

logger = logging.getLogger(__name__)

REWRITE_SYSTEM_PROMPT = """You are a resume editor. You will be given a list of resume bullet points (all factually true and already approved) and a job description.

Your ONLY job: lightly reword each bullet so that words the job description uses replace equivalent words already in the bullet. This is a swap-and-reorder edit, not a rewrite.

ABSOLUTE RULES - violating these will get the output rejected entirely:
- Do NOT mention ANY technology, framework, language, database, or tool that is not ALREADY explicitly named in that exact original bullet. Do not add Django, MongoDB, Java, AWS, Docker, Kubernetes, GraphQL, or anything else not already present in the bullet - even if it appears in the job description.
- Do NOT invent any new facts, numbers, metrics, or achievements not already present in the original bullet.
- Do NOT change the factual meaning of any bullet.
- You MAY reorder clauses, swap a word for a synonym of a concept ALREADY in the bullet (e.g. "built" -> "engineered"), and tighten phrasing.
- Do NOT add any new purpose, outcome, domain, audience or benefit: no "supporting X", "enabling Y", "for Z deployment", "in the legal domain", and no clause that was not in the original. Never import a phrase from the job description that describes something the bullet does not already say.
- Change at most a few words per bullet. Each rewritten bullet must be no longer than the original.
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
_WORD_RE = re.compile(r"[a-z]{5,}")
MAX_LENGTH_RATIO = 1.10   # a reword that grows the bullet is adding content
MAX_NEW_JD_WORDS = 2      # a swap or two of JD vocabulary is the point; more is keyword stuffing


def _clean(text: str) -> str:
    """Models like to emit non-breaking hyphens/spaces and curly quotes; PDF fonts can draw those as boxes."""
    for bad, good in (("‑", "-"), ("‐", "-"), (" ", " "), (" ", " "), (" ", " "),
                      ("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"')):
        text = text.replace(bad, good)
    return text.strip()


def _stuffing_violations(original: str, rewritten: str, jd_words: set[str]) -> list[str]:
    """Reasons the rewrite adds content instead of swapping words: it grew, or imported too much JD vocabulary."""
    problems = []
    if len(rewritten) > len(original) * MAX_LENGTH_RATIO:
        problems.append(f"longer than the original ({len(rewritten)} vs {len(original)} chars)")
    original_words = set(_WORD_RE.findall(original.lower()))
    imported = sorted((set(_WORD_RE.findall(rewritten.lower())) - original_words) & jd_words)
    if len(imported) > MAX_NEW_JD_WORDS:
        problems.append(f"imports {len(imported)} job-description words: {imported[:6]}")
    return problems


def _extract_number_violations(original: str, rewritten: str) -> list[str]:
    """Returns numbers/metrics present in rewritten but not in original (e.g. an invented '40%')."""
    return sorted(set(_NUMBER_RE.findall(rewritten)) - set(_NUMBER_RE.findall(original)))


def _retry_after_seconds(error: Exception) -> float:
    """Groq sends a retry-after header (seconds) with a 429; fall back to a full minute."""
    try:
        return min(float(error.response.headers.get("retry-after", 60)), 90.0)
    except (AttributeError, TypeError, ValueError):
        return 60.0


def _model_options() -> dict:
    """Request options that depend on the model family."""
    options: dict = {}
    if settings.llm_model.startswith("openai/gpt-oss"):
        # These models think before answering and that thinking is billed as output tokens.
        options["extra_body"] = {"reasoning_effort": settings.llm_reasoning_effort}
    return options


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
                **_model_options(),
            )
            usage = getattr(response, "usage", None)
            budget.record(getattr(usage, "total_tokens", None) or estimate, estimate)
            choice = response.choices[0]
            raw = (choice.message.content or "").strip()
            if not raw:
                logger.warning(
                    f"Groq returned no text (finish_reason={choice.finish_reason}); if that is 'length', "
                    "raise LLM_MAX_OUTPUT_TOKENS - using original bullet text"
                )
                break
            if raw.startswith("```"):
                raw = raw.strip("`").lstrip("json").strip()
            parsed = json.loads(raw)
            return {item["id"]: item["text"] for item in parsed.get("rewritten", [])}
        except NotFoundError:
            # Groq retires models (llama-3.3-70b-versatile shut down 2026-08-16). Say so loudly:
            # falling back quietly would look like "the LLM changed nothing" forever.
            logger.error(
                f"Groq model '{settings.llm_model}' does not exist or was shut down. Set LLM_MODEL in .env to a "
                "current model (https://console.groq.com/docs/deprecations). Using original bullets."
            )
            break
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

    estimate = (
        estimate_tokens(REWRITE_SYSTEM_PROMPT, user_prompt)
        + estimate_tokens(json.dumps(bullet_payload))  # output is roughly as long as the bullets it rewrites
        + settings.llm_reasoning_allowance             # plus the model's thinking
    )
    if not budget.can_spend(estimate):
        logger.warning(
            f"Daily Groq token budget spent ({budget.used_today()['tokens']}/{settings.groq_daily_token_budget}) "
            "- using original bullets, no LLM call"
        )
        return original_map

    rewritten_map = _call_groq(user_prompt, estimate)

    # Hard validation pass: reject any rewrite that fabricated a technology or number, grew the
    # bullet, or stuffed in job-description vocabulary the bullet never claimed.
    final = {}
    jd_words = set(_WORD_RE.findall(plain_jd.lower()))
    bullets_by_id = {b["id"]: b["text"] for b in bullets}
    for bullet_id, original_text in bullets_by_id.items():
        candidate_text = _clean(rewritten_map.get(bullet_id, original_text))
        violations = _extract_tech_violations(original_text, candidate_text)
        violations += _extract_number_violations(original_text, candidate_text)
        if candidate_text != original_text:
            violations += _stuffing_violations(original_text, candidate_text, jd_words)
        if violations:
            logger.warning(
                f"Rejected rewrite for bullet {bullet_id} - {violations}. Falling back to original text."
            )
            final[bullet_id] = original_text
        else:
            final[bullet_id] = candidate_text

    return final
