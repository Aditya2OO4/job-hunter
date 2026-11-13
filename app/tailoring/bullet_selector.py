"""
Bullet selection: given a scored job and resume_master.json, picks the most
relevant bullets per section (skill-overlap-first, per tailoring_rules in the master file).

This always runs BEFORE the LLM rewrite step - we never let the LLM invent
bullets or facts, only reorder/select from this real bullet bank and then
rephrase wording to mirror JD language (never_fabricate: true in master config).
"""
from app.matching.scorer import load_resume_master


def _norm(skill: str) -> str:
    """'WebSockets' / 'websocket' / 'web-sockets' compare equal (taxonomy names are singular, tags often plural)."""
    s = skill.lower().replace("-", "").replace(" ", "").replace("_", "")
    return s[:-1] if s.endswith("s") and len(s) > 3 else s


def _bullet_relevance(bullet: dict, jd_skills: set[str]) -> int:
    bullet_tags = set(_norm(t) for t in bullet.get("tags", []))
    return len(bullet_tags & jd_skills)


def select_bullets_for_job(matched_skills: list[str]) -> dict:
    """
    Returns a dict shaped like:
    {
      "experience": [{"entry_id":..., "title":..., "duration":..., "bullets":[...]}],
      "academic_projects": [...],
      "personal_projects": [...]
    }
    Each section's entries are sorted by relevance, each entry's bullets trimmed
    to max_bullets_per_section.
    """
    master = load_resume_master()
    jd_skills = set(_norm(s) for s in matched_skills)
    max_bullets = master["tailoring_rules"]["max_bullets_per_section"]

    result = {}
    for section in ("experience", "academic_projects", "personal_projects"):
        entries = master.get(section, [])
        scored_entries = []
        for entry in entries:
            entry_tags = set(_norm(t) for t in entry.get("tags", []))
            entry_score = len(entry_tags & jd_skills)

            bullets_sorted = sorted(
                entry["bullets"],
                key=lambda b: _bullet_relevance(b, jd_skills),
                reverse=True,
            )
            top_bullets = bullets_sorted[:max_bullets]

            scored_entries.append({
                "entry_id": entry["id"],
                "title": entry["title"],
                "duration": entry.get("duration"),
                "github": entry.get("github"),
                "relevance": entry_score,
                "bullets": top_bullets,
                "selected_bullet_ids": [b["id"] for b in top_bullets],
            })

        # Sort entries by relevance descending, but keep all - we don't drop
        # entire experience/project entries, only trim bullet counts within them
        scored_entries.sort(key=lambda e: e["relevance"], reverse=True)
        result[section] = scored_entries

    return result
