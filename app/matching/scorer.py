"""
Matching engine: scores a job description against resume_master.json using the
TalentBridge Resume Analyzer's method - same skill taxonomy, same required/preferred
split, same final blend - with no LLM involved.

    skills      (0.43)  80% required-skill coverage + 20% preferred-skill coverage
    experience  (0.42)  candidate years / years the JD asks for (only if the JD states any)
    education   (0.15)  does the candidate's degree satisfy the JD's degree line (only if it names one)

Components the JD doesn't mention are switched off and the remaining weights are
renormalised, exactly as the analyzer's calculate_final_score does.

One deliberate addition: skill coverage is scaled by how many skills the JD actually
names (full confidence at MIN_JD_SKILLS). Aggregators return 2-3 sentence snippets, and
"needs Python" would otherwise be a 100% match from a single word.
"""
import json
import re
from datetime import datetime
from functools import lru_cache

from app.core.config import settings
from app.matching.filters import required_years
from app.matching.skills import (
    SKILL_TAXONOMY,
    _DEGREE_PATTERNS,
    expand_skills,
    extract_skills,
    parse_jd,
    register_extra_skills,
)

WEIGHT_SKILLS = 0.43
WEIGHT_EXPERIENCE = 0.42
WEIGHT_EDUCATION = 0.15
REQUIRED_SHARE = 0.8
PREFERRED_SHARE = 0.2
MIN_JD_SKILLS = 4

# resume_master.json "excluded_explicit" entry -> taxonomy category it rules out wholesale.
_EXCLUDED_CATEGORIES = {"frontend frameworks": "frontend", "cybersecurity": "cybersecurity"}
# Tags that describe a project rather than name a skill.
_TAG_STOPLIST = {"realtime", "multilingual", "payments", "backend", "intern", "internship"}
# Parenthetical qualifiers describing proficiency, not a skill name: "Docker (basic)".
_NON_SKILL_QUALIFIERS = {"basic", "local models", "as a personal skill claim"}


@lru_cache(maxsize=1)
def load_resume_master() -> dict:
    with open(settings.resume_master_path, "r", encoding="utf-8") as f:
        return json.load(f)


def _strip_qualifier(item: str) -> set[str]:
    """'Fine-tuning (BERT)' -> {'fine-tuning (bert)', 'fine-tuning', 'bert'}; 'SQLAlchemy 2.0' -> + 'sqlalchemy'."""
    item = item.lower().strip()
    names = {item}
    m = re.match(r"^(.*?)\s*\((.*)\)$", item)
    if m:
        names.add(m.group(1).strip())
        if m.group(2).strip() not in _NON_SKILL_QUALIFIERS:
            names.add(m.group(2).strip())
    names.add(re.sub(r"\s+\d+(\.\d+)*$", "", item))
    return {n for n in names if n}


_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
_RANGE = re.compile(
    r"(?:([A-Za-z]{3})[a-z]*\.?\s+)?((?:19|20)\d{2})\D{1,6}?"
    r"(present|current|(?:([A-Za-z]{3})[a-z]*\.?\s+)?((?:19|20)\d{2}))",
    re.IGNORECASE,
)


def total_experience_years(entries: list[dict], today: datetime | None = None) -> float:
    """Merged length of the entries' date ranges in years, to month precision (overlaps counted once)."""
    today = today or datetime.now()
    spans = []
    for entry in entries:
        m = _RANGE.search(entry.get("duration") or "")
        if not m:
            continue
        start = int(m.group(2)) * 12 + _MONTHS.get((m.group(1) or "jan").lower()[:3], 1)
        if m.group(3).lower() in ("present", "current"):
            end = today.year * 12 + today.month
        else:
            end = int(m.group(5)) * 12 + _MONTHS.get((m.group(4) or "dec").lower()[:3], 12)
        if end >= start:
            spans.append((start, end))
    spans.sort()
    merged: list[list[int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return round(sum(e - s for s, e in merged) / 12, 1)


def degrees_in(text: str) -> set[str]:
    lowered = (text or "").lower()
    return {d for d, pats in _DEGREE_PATTERNS.items() if any(re.search(p, lowered) for p in pats)}


@lru_cache(maxsize=1)
def candidate_profile() -> dict:
    """The resume as the analyzer sees a candidate: canonical skills (relations expanded), years, degrees."""
    master = load_resume_master()
    taxonomy = master["skill_taxonomy"]

    # Skills the resume names that the analyzer's taxonomy lacks (Twilio, Deepgram, ...):
    # registered so a JD asking for them counts as a match instead of being invisible.
    extras: dict[str, set[str]] = {}
    for category, items in taxonomy.items():
        if category == "excluded_explicit":
            continue
        for item in items:
            names = _strip_qualifier(item)
            if not extract_skills(" , ".join(names)):
                extras[item.lower()] = names
    register_extra_skills(extras)
    for section in ("experience", "academic_projects", "personal_projects"):
        for entry in master.get(section, []):
            for tag in entry.get("tags", []):
                t = str(tag).lower()
                if t.isalpha() and len(t) >= 4 and t not in _TAG_STOPLIST and not extract_skills(t):
                    extras.setdefault(t, {t})
    register_extra_skills(extras)

    parts: list[str] = []
    for category, items in taxonomy.items():
        if category != "excluded_explicit":
            parts.extend(items)
    for section in ("experience", "academic_projects", "personal_projects"):
        for entry in master.get(section, []):
            parts.append(entry.get("title", ""))
            parts.extend(str(t) for t in entry.get("tags", []))
            parts.extend(b["text"] for b in entry.get("bullets", []))
    skills = expand_skills(extract_skills("\n".join(parts)))

    excluded = {x.lower() for x in taxonomy.get("excluded_explicit", [])}
    for entry in list(excluded):
        category = _EXCLUDED_CATEGORIES.get(entry)
        if category:
            excluded.update(SKILL_TAXONOMY.get(category, {}).keys())
    skills = {s for s in skills if s.lower() not in excluded}

    education = (master.get("candidate", {}).get("education") or {}).get("degree", "")
    return {
        "skills": skills,
        "years": total_experience_years(master.get("experience", [])),
        "degrees": degrees_in(education),
    }


def reset_caches() -> None:
    """For tests / after editing resume_master.json."""
    load_resume_master.cache_clear()
    candidate_profile.cache_clear()


def score_job(jd_text: str) -> dict:
    """
    Returns {
      "score": 0-1, "passes_threshold": bool,
      "skill_match_ratio": 0-1 (skills component), "experience_score": 0-1|None, "education_score": 0-1|None,
      "matched_skills": [...], "missing_skills": [...], "required_skills": [...], "preferred_skills": [...],
      "experience_required_years": int|None, "candidate_experience_years": float,
    }
    """
    cand = candidate_profile()
    parsed = parse_jd(jd_text or "")
    required, preferred = parsed["required"], parsed["preferred"]
    all_jd = required | preferred
    matched = all_jd & cand["skills"]

    required_ratio = len(required & cand["skills"]) / len(required) if required else 0.0
    preferred_ratio = len(preferred & cand["skills"]) / len(preferred) if preferred else 0.0
    coverage = REQUIRED_SHARE * required_ratio + PREFERRED_SHARE * preferred_ratio if preferred else required_ratio
    skill_score = coverage * min(1.0, len(all_jd) / MIN_JD_SKILLS)

    years_needed = required_years(jd_text or "")
    experience_score = None
    if years_needed:  # None or 0 -> the JD asks for no experience, component off
        experience_score = min(1.0, cand["years"] / years_needed)

    education_score = None
    if parsed["degrees"]:
        education_score = 1.0 if parsed["degrees"] & cand["degrees"] else 0.0

    components = [(WEIGHT_SKILLS, skill_score)]
    if experience_score is not None:
        components.append((WEIGHT_EXPERIENCE, experience_score))
    if education_score is not None:
        components.append((WEIGHT_EDUCATION, education_score))
    total_weight = sum(w for w, _ in components)
    final = round(sum(w * s for w, s in components) / total_weight, 4)

    return {
        "score": final,
        "passes_threshold": final >= settings.min_match_score_to_tailor and len(matched) >= settings.min_matched_skills,
        "skill_match_ratio": round(skill_score, 4),
        "experience_score": None if experience_score is None else round(experience_score, 4),
        "education_score": None if education_score is None else round(education_score, 4),
        "matched_skills": sorted(matched),
        "missing_skills": sorted(all_jd - matched),
        "required_skills": sorted(required),
        "preferred_skills": sorted(preferred),
        "experience_required_years": years_needed,
        "candidate_experience_years": cand["years"],
    }
