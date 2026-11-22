"""
Company job boards on Greenhouse, Lever, Ashby and SmartRecruiters - the main source of on-site and
hybrid roles in Indian cities, with exact location, publish date and the full JD.

All four expose public JSON board APIs, so this needs no keys and scrapes nothing.
Per run it lists every board (cheap), drops what the filters would drop anyway (too old,
wrong place, senior title, role family that can't match), and downloads descriptions
only for the survivors - otherwise ~30 boards means megabytes of HTML for sales roles.

The built-in slugs below were checked live and each has India-based openings. Add more
with EXTRA_GREENHOUSE_BOARDS / EXTRA_LEVER_BOARDS / EXTRA_ASHBY_BOARDS / EXTRA_SMARTRECRUITERS_BOARDS
in .env (the slug is the last part of the company's careers URL, e.g. boards.greenhouse.io/<slug>;
for SmartRecruiters it's the company id in jobs.smartrecruiters.com/<id>, case-sensitive).
"""
import logging
import re
from concurrent.futures import ThreadPoolExecutor

from app.core.config import settings
from app.ingestion import ashby, greenhouse, lever, smartrecruiters
from app.ingestion.common import parse_dt
from app.matching.filters import check_fit

logger = logging.getLogger(__name__)

GREENHOUSE_BOARDS = [
    "okta", "databricks", "zscaler", "mongodb", "purestorage", "stripe", "inmobi", "gitlab",
    "sigmoid", "rubrik", "pubmatic", "razorpaysoftwareprivatelimited", "glance", "elastic",
    "netskope", "airbnb", "sumologic", "twilio", "druva", "coinbase", "datadog", "groww",
    "commvault", "zuora", "contentstack", "observeai", "newrelic", "samsara", "mixpanel",
    "figma", "workato", "anaplan", "toast", "smartsheet", "fivetran", "zoominfo", "roblox", "jfrog",
    "flexport", "yext", "thoughtworks", "grafanalabs", "turing", "truefoundry", "cresta",
]
LEVER_BOARDS = ["paytm", "meesho", "zeta", "mindtickle", "cred", "nium", "spotify", "fampay"]
ASHBY_BOARDS = [
    "sarvam", "ema", "snowflake", "clickhouse", "harvey", "openai", "anyscale", "atlan", "notion", "writer",
    "elevenlabs", "temporal",
]
# Company ids, case-sensitive. Each was checked live to have postings in India.
SMARTRECRUITERS_BOARDS = ["BoschGroup", "Freshworks", "ServiceNow", "Experian", "NielsenIQ", "Grab"]

MAX_DETAILS_PER_BOARD = 25
_INDIA = re.compile(
    r"india|pune|mumbai|hyderabad|bengaluru|bangalore|gurgaon|gurugram|noida|delhi|chennai|kolkata|ahmedabad", re.I
)


def _csv(value: str) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def _slugs(built_in: list[str], extra: str) -> list[str]:
    return list(dict.fromkeys(built_in + _csv(extra)))


def _worth_reading(title: str, location: str, remote: bool, posted_at) -> bool:
    """The filters that don't need the JD: role family, seniority in the title, age and place."""
    ok, _ = check_fit({"title": title, "location": location, "remote": remote, "posted_at": posted_at, "jd_raw_text": ""})
    return ok


def fetch_greenhouse_board(slug: str) -> list[dict]:
    index = greenhouse.fetch_company_jobs(slug, content=False)
    wanted = []
    for raw in index:
        location = (raw.get("location") or {}).get("name", "")
        posted = parse_dt(raw.get("first_published") or raw.get("updated_at"))
        if _worth_reading(raw.get("title", ""), location, "remote" in location.lower(), posted):
            wanted.append(raw)
    jobs = []
    for raw in wanted[:MAX_DETAILS_PER_BOARD]:
        detail = greenhouse.fetch_job_detail(slug, raw["id"])
        if detail:
            jobs.append(greenhouse.normalize_job(slug, {**raw, **detail}))
    return jobs


def fetch_lever_board(slug: str) -> list[dict]:
    jobs = []
    for raw in lever.fetch_company_jobs(slug):  # Lever returns descriptions in the list call
        job = lever.normalize_job(slug, raw)
        if _worth_reading(job["title"], job["location"], job["remote"], job["posted_at"]):
            jobs.append(job)
    return jobs[:MAX_DETAILS_PER_BOARD]


def fetch_ashby_board(slug: str) -> list[dict]:
    jobs = []
    for raw in ashby.fetch_company_jobs(slug):
        locations = ashby._locations(raw)
        # Many postings list several offices; show the Indian one if there is one.
        india = next((loc for loc in locations if _INDIA.search(loc)), None)
        job = ashby.normalize_job(slug, raw, preferred_location=india)
        if _worth_reading(job["title"], job["location"], job["remote"], job["posted_at"]):
            jobs.append(job)
    return jobs[:MAX_DETAILS_PER_BOARD]


def fetch_smartrecruiters_board(company_id: str) -> list[dict]:
    wanted = []
    for raw in smartrecruiters.fetch_company_postings(company_id):  # already India-only
        job = smartrecruiters.normalize_job(company_id, raw)
        if _worth_reading(job["title"], job["location"], job["remote"], job["posted_at"]):
            wanted.append(raw)
    jobs = []
    for raw in wanted[:MAX_DETAILS_PER_BOARD]:
        detail = smartrecruiters.fetch_posting_detail(company_id, raw["id"])
        if detail:
            jobs.append(smartrecruiters.normalize_job(company_id, {**raw, **detail}))
    return jobs


def fetch_jobs() -> list[dict]:
    tasks = (
        [(fetch_greenhouse_board, s) for s in _slugs(GREENHOUSE_BOARDS, settings.extra_greenhouse_boards)]
        + [(fetch_lever_board, s) for s in _slugs(LEVER_BOARDS, settings.extra_lever_boards)]
        + [(fetch_ashby_board, s) for s in _slugs(ASHBY_BOARDS, settings.extra_ashby_boards)]
        + [(fetch_smartrecruiters_board, s) for s in _slugs(SMARTRECRUITERS_BOARDS, settings.extra_smartrecruiters_boards)]
    )

    def run(task):
        fetch, slug = task
        try:
            return fetch(slug)
        except Exception as e:  # one dead board must not lose the other 40
            logger.warning(f"{fetch.__name__}('{slug}') failed: {e}")
            return []

    with ThreadPoolExecutor(max_workers=8) as pool:
        batches = list(pool.map(run, tasks))
    jobs = [job for batch in batches for job in batch]
    logger.info(f"Company boards: {len(jobs)} candidate jobs from {len(tasks)} boards")
    return jobs
