"""
Orchestrates the full ingestion -> resolve -> score pipeline across all sources.
This is what the Celery beat schedule will call periodically.
"""
import logging
import time

from app.core.config import settings
from app.ingestion import adzuna, remoteok, jooble, url_resolver
from app.ingestion.dedup import make_dedup_key
from app.matching.filters import check_fit
from app.matching.scorer import score_job

logger = logging.getLogger(__name__)

SOURCES = (
    ("adzuna", adzuna.fetch_jobs),
    ("jooble", jooble.fetch_jobs),
    ("remoteok", remoteok.fetch_jobs),
)


def pull_all_sources() -> tuple[list[dict], dict]:
    """
    Pull normalized job dicts from every keyword/aggregator source.
    Returns (jobs, per_source) where per_source maps name -> count or an error
    string, so a dead source is visible in the run summary instead of silent.
    """
    jobs: list[dict] = []
    per_source: dict = {}

    # Greenhouse/Lever direct (company-targeted) ingestion is intentionally NOT
    # called here since Aditya doesn't maintain a company list - they're only
    # reached via url_resolver upgrading aggregator results.
    for name, fetch in SOURCES:
        try:
            fetched = fetch()
            jobs.extend(fetched)
            per_source[name] = len(fetched)
        except Exception as e:
            logger.warning(f"{name} ingestion failed: {e}")
            per_source[name] = f"error: {e}"

    return jobs, per_source


def dedupe_batch(jobs: list[dict]) -> list[dict]:
    """Drop within-batch repeats of the same role seen via different sources (first one wins)."""
    seen: set[str] = set()
    unique = []
    for job in jobs:
        key = make_dedup_key(job.get("company", ""), job.get("title", ""))
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        unique.append(job)
    return unique


def run_pipeline() -> tuple[list[dict], dict]:
    """
    Full pipeline: pull -> dedupe -> resolve ATS upgrades -> score -> fit-filter.
    Returns (scored_jobs, stats). Every job is returned with job["passes"] set;
    those with passes=False are persisted as 'skipped' (with the reason) so we
    keep a record of what was seen, but the application layer only acts on
    passes=True jobs.
    """
    started = time.monotonic()
    url_resolver.clear_cache()

    raw_jobs, per_source = pull_all_sources()
    jobs = dedupe_batch(raw_jobs)
    scored_jobs = []
    deadline_hit = False

    for job in jobs:
        # Resolving ATS upgrades is the only slow step (network per board). Past
        # the deadline, keep scoring on the aggregator text rather than losing the run.
        if time.monotonic() - started < settings.ingest_deadline_seconds:
            job = url_resolver.upgrade_job_if_possible(job)
        else:
            deadline_hit = True

        scoring = score_job(job["jd_raw_text"])
        job["match_score"] = scoring["score"]
        job["match_breakdown"] = scoring

        fit_ok, fit_reason = check_fit(job)
        job["passes"] = scoring["passes_threshold"] and fit_ok
        if scoring["passes_threshold"] and not fit_ok:
            job["skip_reason"] = fit_reason
        elif not scoring["passes_threshold"]:
            job["skip_reason"] = f"Below {settings.min_match_score_to_tailor:.0%} match threshold"
        else:
            job["skip_reason"] = None
        scored_jobs.append(job)

    passing = sum(1 for j in scored_jobs if j["passes"])
    stats = {
        "per_source": per_source,
        "pulled": len(raw_jobs),
        "after_dedup": len(jobs),
        "passed": passing,
        "resolve_deadline_hit": deadline_hit,
    }
    logger.info(f"Pipeline run: {stats}")
    return scored_jobs, stats
