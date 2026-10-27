"""
Orchestrates the full ingestion -> resolve -> score pipeline across all sources.
This is what the Celery beat schedule will call periodically.
"""
import logging

from app.core.config import settings
from app.ingestion import adzuna, remoteok, jooble, url_resolver
from app.matching.scorer import score_job

logger = logging.getLogger(__name__)


def pull_all_sources() -> list[dict]:
    """Pull normalized job dicts from every keyword/aggregator source."""
    jobs = []

    try:
        jobs.extend(adzuna.fetch_jobs())
    except Exception as e:
        logger.warning(f"Adzuna ingestion failed: {e}")

    try:
        jobs.extend(jooble.fetch_jobs())
    except Exception as e:
        logger.warning(f"Jooble ingestion failed: {e}")

    try:
        jobs.extend(remoteok.fetch_jobs())
    except Exception as e:
        logger.warning(f"RemoteOK ingestion failed: {e}")

    # Greenhouse/Lever direct (company-targeted) ingestion is intentionally NOT
    # called here since Aditya doesn't maintain a company list - they're only
    # reached via url_resolver upgrading aggregator results.

    return jobs


def run_pipeline() -> list[dict]:
    """
    Full pipeline: pull -> resolve ATS upgrades -> score.
    Returns scored job dicts ready for DB persistence. Jobs below threshold
    are still returned (tagged passes_threshold=False) so we have a record
    of what was seen and skipped, but the application layer will only act
    on passes_threshold=True jobs.
    """
    raw_jobs = pull_all_sources()
    scored_jobs = []

    for job in raw_jobs:
        job = url_resolver.upgrade_job_if_possible(job)
        scoring = score_job(job["jd_raw_text"])
        job["match_score"] = scoring["score"]
        job["match_breakdown"] = scoring
        scored_jobs.append(job)

    passing = [j for j in scored_jobs if j["match_breakdown"]["passes_threshold"]]
    logger.info(
        f"Pipeline run: {len(raw_jobs)} pulled, {len(passing)} passed "
        f"{settings.min_match_score_to_tailor:.0%} threshold"
    )
    return scored_jobs
