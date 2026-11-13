"""
Skill extraction and rule-based JD parsing.

Ported from the TalentBridge Resume Analyzer (skill_taxonomy.py, skill_relations.py,
skill_extractor.py, jd_parser.py) so a job is scored by the same taxonomy and the same
required/preferred logic as the analyzer - minus every LLM call (jd_ai_parser,
evaluate_resume_quality), which keeps scoring free, instant and deterministic.

Changes from the analyzer, each there for a reason:
- Lookup is by word n-gram against one alias dictionary, not 880 regex scans per text.
- The analyzer's `\\b...\\b` can never match "C++", "C#" or ".NET" before punctuation or a
  space; these match here.
- Aliases that are ordinary words or letters ("do", "cv", "go", "c", "r", "next", "less")
  are dropped or only match in their real casing next to programming vocabulary. Left
  alone they put random skills into the JD and drag every score down.
- The JD parser splits required vs preferred skills by section headings and inline cues
  instead of asking an LLM to do it.
"""
import html
import re
from functools import lru_cache

from app.matching.taxonomy.skill_relations import SKILL_RELATIONS
from app.matching.taxonomy.skill_taxonomy import SKILL_TAXONOMY

# Aliases too ambiguous to use at all ("do" -> DigitalOcean, "cv" -> computer vision, ...).
_DROP_ALIASES = {
    "do", "ha", "ir", "ia", "md", "ws", "cv", "pd", "np", "tf", "sh", "py", "bq", "wp", "xd",
    "kt", "vb", "sol", "spring", "rails", "vault", "consul", "nomad", "packer", "phoenix",
    # Ordinary words that are also an alias in the taxonomy: "make" (Make.com) fired in 148 of
    # 316 real JDs, "https" in 136 (from links). The specific forms (make.com, microsoft excel,
    # soc 2, code review) still match.
    "make", "segment", "compliance", "san", "nas", "routing", "switching", "http", "https",
    "excel", "apache", "peer review",
}
# Real skills whose name is also an English word/letter: counted only in exact
# Title/UPPER case, followed by a delimiter, on a line that talks about skills.
_CASED_CONTEXT_ALIASES = {
    "c", "r", "go", "rust", "swift", "next", "less", "express", "gin", "fiber", "elm", "zig",
    "nim", "crystal", "apex", "spark", "beam", "hive", "sketch", "unity",
}
# Acronyms that only count in capitals ("ML"), never as a lowercase word. "AI" is left out
# on purpose: it is in nearly every JD, so as a "skill" it hands every job a free match.
_UPPER_ONLY_ALIASES = {"ml", "dl", "rl", "bi", "js", "ts"}

_TECH_CUE = re.compile(
    r"\b(language|languages|programming|developer|engineer|proficien\w*|experience|skills?|"
    r"stack|frameworks?|librar\w+|knowledge|familiar\w*|expertise|tools?|technolog\w+)\b",
    re.IGNORECASE,
)
_NOT_A_SKILL_AFTER = re.compile(
    r"\s+(to|for|the|a|an|is|are|live|getter|ahead|beyond|through|over|live|with the)\b", re.IGNORECASE
)

_MAX_PHRASE_WORDS = 5


_URL = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)


def to_plain_text(text: str) -> str:
    """HTML (possibly entity-escaped, as Greenhouse returns it) -> text with line breaks kept; links removed."""
    text = html.unescape(text or "")
    if "<" in text:
        text = re.sub(r"(?i)<\s*(br|/p|/div|/li|/h[1-6]|/ul|/ol|/tr)\s*/?>", "\n", text)
        text = re.sub(r"(?i)<\s*li[^>]*>", "\n- ", text)
        text = re.sub(r"<[^>]+>", " ", text)
        text = html.unescape(text)
    return _URL.sub(" ", text)


def _norm_alias(alias: str) -> str:
    return re.sub(r"\s+", " ", alias.lower().replace("-", " ")).strip()


@lru_cache(maxsize=1)
def _alias_index() -> tuple[dict[str, tuple[str, ...]], dict[str, str], dict[str, str], re.Pattern | None]:
    """(alias -> canonical skills, cased-context aliases, upper-only aliases, slash-alias protector)."""
    index: dict[str, list[str]] = {}
    cased: dict[str, str] = {}
    upper_only: dict[str, str] = {}
    slashed: set[str] = set()
    for skills in SKILL_TAXONOMY.values():
        for canonical, aliases in skills.items():
            for alias in {canonical, *aliases}:
                a = alias.lower().strip()
                if not a or a in _DROP_ALIASES:
                    continue
                if a in _UPPER_ONLY_ALIASES:
                    upper_only[a] = canonical
                    continue
                if a in _CASED_CONTEXT_ALIASES:
                    cased[a] = canonical
                    continue
                key = _norm_alias(a)
                if "/" in key:
                    slashed.add(key)
                    key = key.replace("/", "§")
                bucket = index.setdefault(key, [])
                if canonical not in bucket:
                    bucket.append(canonical)
    for canonical, aliases in _EXTRA_SKILLS.items():
        for alias in aliases | {canonical}:
            key = _norm_alias(alias)
            if key and key not in _DROP_ALIASES:
                bucket = index.setdefault(key, [])
                if canonical not in bucket:
                    bucket.append(canonical)
    protector = None
    if slashed:
        protector = re.compile("|".join(re.escape(s) for s in sorted(slashed, key=len, reverse=True)))
    return {k: tuple(v) for k, v in index.items()}, cased, upper_only, protector


_EXTRA_SKILLS: dict[str, set[str]] = {}


def register_extra_skills(extra: dict[str, set[str]]) -> None:
    """Teach the extractor skills the taxonomy lacks (e.g. Twilio, Deepgram): {canonical: {aliases}}."""
    _EXTRA_SKILLS.clear()
    _EXTRA_SKILLS.update(extra)
    _alias_index.cache_clear()


def _lookup_table() -> dict[str, tuple[str, ...]]:
    return _alias_index()[0]


def _normalize_text(text: str) -> str:
    low = text.lower()
    protector = _alias_index()[3]
    if protector:
        low = protector.sub(lambda m: m.group(0).replace("/", "§"), low)
    low = low.replace("/", " ").replace("-", " ")
    return re.sub(r"[^a-z0-9.+#§ ]", " ", low)


def _phrase_hits(plain: str) -> set[str]:
    table = _lookup_table()
    tokens = [t.rstrip(".") for t in _normalize_text(plain).split()]
    tokens = [t for t in tokens if t]
    found: set[str] = set()
    for i in range(len(tokens)):
        for n in range(1, _MAX_PHRASE_WORDS + 1):
            if i + n > len(tokens):
                break
            phrase = " ".join(tokens[i:i + n])
            for cand in (phrase, phrase.lstrip("."), phrase[:-1] if phrase.endswith("s") else None):
                if cand and cand in table:
                    found.update(table[cand])
                    break
    return found


def _line_of(text: str, pos: int) -> str:
    start = text.rfind("\n", 0, pos) + 1
    end = text.find("\n", pos)
    return text[start: end if end != -1 else len(text)]


def _cased_hits(plain: str) -> set[str]:
    _, cased, upper_only, _ = _alias_index()
    found: set[str] = set()
    for alias, canonical in cased.items():
        for form in {alias.capitalize(), alias.upper()}:
            pattern = rf"(?<![A-Za-z0-9_.+#/&-]){re.escape(form)}(?![A-Za-z0-9_+#&-])"
            for m in re.finditer(pattern, plain):
                if _NOT_A_SKILL_AFTER.match(plain[m.end(): m.end() + 14]):
                    continue
                if _TECH_CUE.search(_line_of(plain, m.start())):
                    found.add(canonical)
                    break
    for alias, canonical in upper_only.items():
        if re.search(rf"(?<![A-Za-z0-9_.+#/&-]){re.escape(alias.upper())}(?![A-Za-z0-9_+#&])", plain):
            found.add(canonical)
    return found


def extract_skills(text: str) -> set[str]:
    """Canonical skill names found in text (HTML is fine)."""
    plain = to_plain_text(text)
    return _phrase_hits(plain) | _cased_hits(plain)


def expand_skills(skills: set[str]) -> set[str]:
    """Add the skills each skill implies (FastAPI -> Python, REST API, backend ...)."""
    expanded = set(skills)
    for skill in skills:
        expanded.update(SKILL_RELATIONS.get(skill, {}).get("implies", []))
    return expanded


# --- JD parsing ----------------------------------------------------------------------

_PREFERRED_CUE = re.compile(
    r"\b(preferred|nice[- ]to[- ]have|good[- ]to[- ]have|great to have|bonus|a plus|added advantage|"
    r"desirable|optional)\b",
    re.IGNORECASE,
)
_REQUIRED_HEAD = re.compile(
    r"\b(required|requirements?|qualifications?|must[- ]have|mandatory|what you(?:'|’)?ll need|"
    r"looking for|who you are|about you|skills?|you have|you bring|responsibilit\w+|"
    r"what you(?:'|’)?ll do|your role|the role|duties|the job)\b",
    re.IGNORECASE,
)
_IGNORED_HEAD = re.compile(
    r"\b(about us|about the company|about the team|our company|benefits|perks|what we offer|"
    r"why join|why you(?:'|’)?ll love|our (?:culture|values|mission)|equal opportunity|how to apply|"
    r"compensation|salary)\b",
    re.IGNORECASE,
)
_BULLET = re.compile(r"^\s*(?:[-*•·–]|\d+[.)])\s+")

_DEGREE_PATTERNS = {
    "bachelors": [r"bachelor", r"b\.\s?tech", r"\bbtech\b", r"\bb\.e\.?(?=\s|,|\)|$)", r"\bb\.?sc\b", r"undergraduate degree"],
    "masters": [r"master(?:'?s)?\b", r"m\.\s?tech", r"\bmtech\b", r"\bm\.?sc\b", r"\bmba\b"],
    "phd": [r"ph\.?\s?d", r"doctorate"],
}


_ANY_HEAD = re.compile(f"{_PREFERRED_CUE.pattern}|{_REQUIRED_HEAD.pattern}|{_IGNORED_HEAD.pattern}", re.IGNORECASE)


def _is_heading(line: str) -> bool:
    """A short line that introduces a section. A line that names skills is content, never a heading."""
    s = line.strip()
    if not s or len(s) > 70 or _BULLET.match(line):
        return False
    shaped_like_heading = (
        s.endswith(":")
        or (s.isupper() and len(s) > 3)
        or (len(s.split()) <= 5 and bool(_ANY_HEAD.search(s)) and not s.endswith((".", ",", ";")))
    )
    return shaped_like_heading and not extract_skills(s)


def parse_jd(jd_text: str) -> dict:
    """
    {"required": set, "preferred": set, "degrees": set, "text": str}

    No headings at all (typical for aggregator snippets) -> everything is required.
    """
    plain = to_plain_text(jd_text)
    state = "required"
    required_lines: list[str] = []
    preferred_lines: list[str] = []

    for line in plain.splitlines():
        if not line.strip():
            continue
        if _is_heading(line):
            if _PREFERRED_CUE.search(line):
                state = "preferred"
            elif _REQUIRED_HEAD.search(line):
                state = "required"
            elif _IGNORED_HEAD.search(line):
                state = "ignored"
            else:
                state = "required"
            continue
        if state == "ignored":
            continue
        if state == "preferred" or _PREFERRED_CUE.search(line):
            preferred_lines.append(line)
        else:
            required_lines.append(line)

    required_text = "\n".join(required_lines)
    required = extract_skills(required_text)
    preferred = extract_skills("\n".join(preferred_lines)) - required
    if not required and preferred:
        required, preferred = preferred, set()

    degrees = set()
    lowered = required_text.lower()
    for degree, patterns in _DEGREE_PATTERNS.items():
        if any(re.search(p, lowered) for p in patterns):
            degrees.add(degree)

    return {"required": required, "preferred": preferred, "degrees": degrees, "text": plain}
