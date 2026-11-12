"""
Cross-source de-duplication.

The same posting routinely shows up via Adzuna AND Jooble AND (after ATS
resolution) Greenhouse/Lever, each with a different (source, source_job_id).
Without this, one role becomes several Application rows and gets applied to
more than once. The key is deliberately coarse (company + title, normalized):
if it errs, it errs toward *not* applying twice to the same role.
"""
import re

_COMPANY_SUFFIXES = {
    "inc", "llc", "ltd", "limited", "pvt", "private", "corp", "corporation",
    "co", "gmbh", "plc", "technologies", "technology", "solutions", "software",
}
# Level/contract noise that varies between listings of the same role.
_TITLE_NOISE = re.compile(r"\b(remote|hybrid|onsite|on-site|full[- ]?time|part[- ]?time|contract)\b")


def _tokens(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9+#]+", " ", (text or "").lower()).split()


def normalize_company(company: str) -> str:
    toks = [t for t in _tokens(company) if t not in _COMPANY_SUFFIXES]
    return " ".join(toks)


def normalize_title(title: str) -> str:
    cleaned = _TITLE_NOISE.sub(" ", (title or "").lower())
    return " ".join(_tokens(cleaned))


def make_dedup_key(company: str, title: str) -> str | None:
    """Stable key for 'same role at same company'. None if either part is empty/unknown."""
    c, t = normalize_company(company), normalize_title(title)
    if not c or not t or c == "unknown":
        return None
    return f"{c}|{t}"
