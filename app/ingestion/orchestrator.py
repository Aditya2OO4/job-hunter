"""
Orchestrates the full ingestion -> filter -> score -> rank pipeline across all sources.
This is what the Celery beat schedule (and scripts/pull_jobs.py) calls.

Order matters for cost:
  1. pull every source in parallel
  2. drop within-batch duplicates, then jobs already in the DB
  3. cheap filters (age, place, seniority, stated years)  <- no network, kills most jobs
  4. resolve aggregator links to their ATS page (the only slow step), then score
  5. keep the best MAX_JOBS_PER_RUN passing jobs; the rest are left unsaved so the next
     run offers them again - nothing past the cap ever reaches tailoring or the LLM
"""
import logging
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from app.core.config import settings
from app.ingestion import adzuna, company_boards, jooble, remote_boards, remoteok, url_resolver
from app.ingestion.dedup import make_dedup_key
from app.matching.filters import check_fit, is_priority_location, reason_kind
from app.matching.scorer import score_job
from app.models.job import SourcePlatform

logger = logging.getLogger(__name__)

SOURCES = (
    ("adzuna", adzuna.fetch_jobs),
    ("jooble", jooble.fetch_jobs),
    ("remoteok", remoteok.fetch_jobs),
    ("remotive", remote_boards.fetch_remotive),
    ("himalayas", remote_boards.fetch_himalayas),
    ("jobicy", remote_boards.fetch_jobicy),
    ("weworkremotely", remote_boards.fetch_weworkremotely),
    ("company_boards", company_boards.fetch_jobs),
)

# Already read straight from the ATS, so there is nothing to upgrade.
_CANONICAL_SOURCES = {SourcePlatform.greenhouse, SourcePlatform.lever, SourcePlatform.ashby}
PRIORITY_BONUS = 0.05  # ranking nudge for Pune/Mumbai/Hyderabad/Bangalore
NEAR_MISS_FLOOR = 0.30  # scored below the gate but close enough to be worth seeing in the dashboard


def pull_all_sources() -> tuple[list[dict], dict]:
    """
    Pull normalized job dicts from every source, in parallel.
    Returns (jobs, per_source) where per_source maps name -> count or an error
    string, so a dead source is visible in the run summary instead of silent.
    """
    def run(entry):
        name, fetch = entry
        try:
            return name, fetch(), None
        except Exception as e:
            logger.warning(f"{name} ingestion failed: {e}")
            return name, [], f"error: {e}"

    jobs: list[dict] = []
    per_source: dict = {}
    with ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
        for name, fetched, error in pool.map(run, SOURCES):
            jobs.extend(fetched)
            per_source[name] = error or len(fetched)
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


def _rank_key(job: dict) -> float:
    return job["match_score"] + (PRIORITY_BONUS if is_priority_location(job) else 0.0)


def run_pipeline(
    is_known: Callable[[dict], bool] | None = None, limit: int | None = None
) -> tuple[list[dict], dict]:
    """
    Full pipeline. Returns (scored_jobs, stats).

    scored_jobs is what should be persisted: the selected passing jobs (passes=True, at
    most `limit`, default MAX_JOBS_PER_RUN) plus a few near-misses saved as 'skipped' with
    their reason. Jobs rejected by the cheap filters, jobs below NEAR_MISS_FLOOR and
    passing jobs beyond the cap are only counted in stats.
    """
    started = time.monotonic()
    limit = settings.max_jobs_per_run if limit is None else limit
    url_resolver.clear_cache()

    raw_jobs, per_source = pull_all_sources()
    jobs = dedupe_batch(raw_jobs)

    already_seen = 0
    if is_known:
        fresh = [j for j in jobs if not is_known(j)]
        already_seen = len(jobs) - len(fresh)
        jobs = fresh

    rejected: Counter = Counter()
    candidates = []
    for job in jobs:
        ok, reason = check_fit(job)
        if ok:
            candidates.append(job)
        else:
            rejected[reason_kind(reason)] += 1

    passing, near_misses = [], []
    deadline_hit = False
    for job in candidates:
        # Resolving ATS upgrades is the only slow step (network per board). Past
        # the deadline, keep scoring on the aggregator text rather than losing the run.
        if job["source"] not in _CANONICAL_SOURCES:
            if time.monotonic() - started < settings.ingest_deadline_seconds:
                job = url_resolver.upgrade_job_if_possible(job)
            else:
                deadline_hit = True

        scoring = score_job(job["jd_raw_text"])
        job["match_score"] = scoring["score"]
        job["match_breakdown"] = scoring

        # Years can be stated only in the full JD, which we may only now have.
        fit_ok, fit_reason = check_fit(job)
        if scoring["passes_threshold"] and fit_ok:
            job["passes"], job["skip_reason"] = True, None
            passing.append(job)
        else:
            job["passes"] = False
            if not fit_ok:
                job["skip_reason"] = fit_reason
            elif scoring["score"] >= settings.min_match_score_to_tailor:
                job["skip_reason"] = (
                    f"Only {len(scoring['matched_skills'])} of your skills found (need {settings.min_matched_skills})"
                )
            else:
                job["skip_reason"] = f"Below {settings.min_match_score_to_tailor:.0%} match threshold"
            if scoring["score"] >= NEAR_MISS_FLOOR:
                near_misses.append(job)
            else:
                rejected["low_score"] += 1

    passing.sort(key=_rank_key, reverse=True)
    selected, deferred = passing[:limit], passing[limit:]
    near_misses.sort(key=lambda j: j["match_score"], reverse=True)
    near_misses = near_misses[: settings.max_near_misses_saved]

    stats = {
        "per_source": per_source,
        "pulled": len(raw_jobs),
        "after_dedup": len(jobs) + already_seen,
        "already_seen": already_seen,
        "rejected_by_filter": dict(rejected),
        "scored": len(candidates),
        "passed": len(passing),
        "selected": len(selected),
        "deferred_over_cap": len(deferred),
        "near_misses_saved": len(near_misses),
        "resolve_deadline_hit": deadline_hit,
        "seconds": round(time.monotonic() - started, 1),
    }
    logger.info(f"Pipeline run: {stats}")
    return selected + near_misses, stats
