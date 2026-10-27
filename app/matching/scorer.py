"""
Matching engine: scores a JobPosting against Aditya's resume_master.json.

Two-signal approach (deterministic, no LLM call needed for scoring - keeps it
fast/cheap/consistent, matching the "deterministic-first" philosophy his ATS
analyzer already uses):

1. Skill taxonomy overlap - exact/fuzzy matches between JD text and known skills
2. TF-IDF cosine similarity - general text similarity between JD and resume bullets

Final score = weighted blend. Anything below settings.min_match_score_to_tailor
(default 0.50 per Aditya's instruction) is skipped entirely - no tailoring, no
application attempt.
"""
import html
import json
import re
from functools import lru_cache

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from app.core.config import settings

SKILL_WEIGHT = 0.70
TEXT_SIM_WEIGHT = 0.30


@lru_cache(maxsize=1)
def load_resume_master() -> dict:
    with open(settings.resume_master_path, "r", encoding="utf-8") as f:
        return json.load(f)


def _flatten_skills(taxonomy: dict) -> set[str]:
    skills = set()
    for category, items in taxonomy.items():
        if category == "excluded_explicit":
            continue
        for item in items:
            skills.add(item.lower())
    return skills


def _flatten_all_bullets(master: dict) -> list[str]:
    """All bullet text across experience, academic, and personal projects - used as the resume's 'document'."""
    bullets = []
    for section in ("experience", "academic_projects", "personal_projects"):
        for entry in master.get(section, []):
            for b in entry.get("bullets", []):
                bullets.append(b["text"])
    return bullets


def _strip_html(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", text or ""))


# Parenthetical qualifiers that describe proficiency rather than name a skill,
# e.g. "Docker (basic)" - these are never used as match aliases on their own.
_NON_SKILL_QUALIFIERS = {"basic", "local models", "as a personal skill claim"}


def _skill_aliases(skill: str) -> set[str]:
    """
    Expand a taxonomy entry into the forms a JD might actually use:
      "Fine-tuning (BERT)"       -> {"fine-tuning (bert)", "fine-tuning", "bert"}
      "Computer Vision (OpenCV)" -> {..., "computer vision", "opencv"}
      "SQLAlchemy 2.0"           -> {"sqlalchemy 2.0", "sqlalchemy"}
    """
    skill = skill.lower().strip()
    aliases = {skill}
    m = re.match(r"^(.*?)\s*\((.*)\)$", skill)
    if m:
        aliases.add(m.group(1).strip())
        if m.group(2).strip() not in _NON_SKILL_QUALIFIERS:
            aliases.add(m.group(2).strip())
    aliases.add(re.sub(r"\s+\d+(\.\d+)*$", "", skill))  # drop trailing version numbers
    return {a for a in aliases if a}


@lru_cache(maxsize=1)
def _skill_patterns() -> dict[str, re.Pattern]:
    """skill -> compiled regex matching any alias as a whole word (optional plural 's')."""
    patterns = {}
    for skill in _flatten_skills(load_resume_master()["skill_taxonomy"]):
        alts = []
        for alias in sorted(_skill_aliases(skill), key=len, reverse=True):
            base = alias[:-1] if alias.endswith("s") and len(alias) > 3 else alias
            alts.append(re.escape(base) + "s?")
        patterns[skill] = re.compile(r"(?<![a-z0-9])(?:" + "|".join(alts) + r")(?![a-z0-9])")
    return patterns


def extract_skill_hits(jd_text: str, known_skills: set[str]) -> dict:
    """
    Find which known skills appear in the JD text (case-insensitive, whole-word).
    Whole-word matching avoids false positives like "git" in "digital" or
    "render" in "rendering"; aliasing lets "Fine-tuning (BERT)" match "BERT".
    """
    jd_lower = _strip_html(jd_text).lower()
    patterns = _skill_patterns()
    hits = sorted(s for s in known_skills if s in patterns and patterns[s].search(jd_lower))
    return {"matched_skills": hits, "match_count": len(hits), "total_known_skills": len(known_skills)}


def text_similarity(jd_text: str, resume_bullets: list[str]) -> float:
    """TF-IDF cosine similarity between JD text and the concatenated resume bullet corpus."""
    jd_clean = _strip_html(jd_text)
    resume_doc = " ".join(resume_bullets)
    if not jd_clean.strip() or not resume_doc.strip():
        return 0.0
    vectorizer = TfidfVectorizer(stop_words="english")
    try:
        tfidf = vectorizer.fit_transform([jd_clean, resume_doc])
    except ValueError:
        return 0.0  # empty vocabulary after stopword removal
    sim = cosine_similarity(tfidf[0:1], tfidf[1:2])[0][0]
    return float(sim)


def score_job(jd_text: str) -> dict:
    """
    Returns:
      {
        "score": float (0-1),
        "skill_match_ratio": float,
        "text_similarity": float,
        "matched_skills": [...],
        "passes_threshold": bool
      }
    """
    master = load_resume_master()
    known_skills = _flatten_skills(master["skill_taxonomy"])
    resume_bullets = _flatten_all_bullets(master)

    skill_info = extract_skill_hits(jd_text, known_skills)
    skill_ratio = skill_info["match_count"] / max(skill_info["total_known_skills"], 1)
    # Normalize skill_ratio - aggregators (Adzuna/Jooble) return short 2-3 sentence
    # snippets, not full JDs, so matching even 4-5 skills is a strong signal.
    # Full JDs (Greenhouse/Lever) will hit 8+ naturally and still cap at 1.0.
    skill_ratio_scaled = min(skill_info["match_count"] / 4, 1.0)

    sim = text_similarity(jd_text, resume_bullets)

    final_score = (SKILL_WEIGHT * skill_ratio_scaled) + (TEXT_SIM_WEIGHT * sim)
    final_score = round(min(final_score, 1.0), 4)

    return {
        "score": final_score,
        "skill_match_ratio": round(skill_ratio_scaled, 4),
        "text_similarity": round(sim, 4),
        "matched_skills": skill_info["matched_skills"],
        "passes_threshold": final_score >= settings.min_match_score_to_tailor,
    }
