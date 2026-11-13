"""
Central configuration for job-hunter.
All secrets/keys come from environment variables (.env) - never hardcoded.
"""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- Database ---
    # Port 5433 = the Postgres container from docker-compose.yml (5432 is often a native install).
    database_url: str = "postgresql+psycopg2://postgres:postgres@localhost:5433/job_hunter"

    # --- Celery / Redis ---
    redis_url: str = "redis://localhost:6379/0"

    # --- Job source API keys ---
    adzuna_app_id: str = ""
    adzuna_app_key: str = ""
    jooble_api_key: str = ""

    # --- LLM for tailoring (rewriting bullets / matching JD language) ---
    groq_api_key: str = ""
    llm_model: str = "llama-3.3-70b-versatile"
    # Token budget guards. Defaults are the LOWEST free-tier figures third-party
    # sources report for llama-3.3-70b-versatile; check console.groq.com/settings/limits
    # for your account and override in .env.
    groq_tpm_limit: int = 6000        # tokens per minute
    groq_rpm_limit: int = 30          # requests per minute
    groq_daily_token_budget: int = 80000  # stop calling the LLM for the day past this
    llm_jd_chars: int = 1800          # job-description characters sent per rewrite call
    llm_max_bullets: int = 8          # most JD-relevant bullets reworded per job (resume has ~21)
    llm_max_output_tokens: int = 1200  # must fit the JSON for llm_max_bullets bullets or the reply is cut off
    llm_usage_path: str = "groq_usage.json"  # local daily usage counter

    # --- Email notifications (manual-action-needed alerts) ---
    smtp_host: str = "smtp.office365.com"
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    notify_email_to: str = ""

    # --- Matching thresholds ---
    min_match_score_to_tailor: float = 0.50
    min_match_score_to_apply: float = 0.70

    # --- Fit filters (applied on top of the score; a job failing any is skipped) ---
    # Candidate is early-career: skip roles asking for more than this many years.
    max_years_experience: int = 2
    # Comma-separated, case-insensitive. A title containing any of these as a whole word is skipped.
    exclude_title_keywords: str = (
        "senior,sr,lead,principal,staff,manager,director,head,architect,vp,sales,recruiter"
    )
    # On-site / hybrid jobs must be in one of these places (substring match on the
    # location text). "india" covers any Indian city; the named cities cover listings
    # that give only a city. Empty = accept any location. Remote jobs skip this check.
    allowed_locations: str = (
        "india,pune,mumbai,navi mumbai,thane,hyderabad,bangalore,bengaluru,"
        "gurgaon,gurugram,noida,delhi,chennai,kolkata,ahmedabad"
    )
    # Ranked first when more jobs pass than max_jobs_per_run allows.
    priority_locations: str = "pune,mumbai,hyderabad,bangalore,bengaluru"
    # Remote jobs are accepted from anywhere in the world, but one explicitly
    # restricted to another region ("US only", "Europe") can't be taken from India.
    remote_worldwide_only: bool = True
    # Ignore postings older than this.
    max_job_age_days: int = 14
    # Hard cap on jobs that pass in one run (and so on jobs that can reach the LLM).
    max_jobs_per_run: int = 15
    # Below-threshold jobs worth keeping visible in the dashboard (best N by score).
    max_near_misses_saved: int = 30
    # A job's title must match this regex (case-insensitive) to be considered at all:
    # it keeps sales/legal/finance/ops roles out, whatever source they came from.
    role_title_pattern: str = (
        r"engineer|developer|dev|devops|sde|software|programmer|data|machine learning|ml|ai|"
        r"scientist|research|python|backend|back-end|full[- ]?stack|nlp|llm|intern|trainee|graduate|analyst"
    )
    # A job needs at least this many of your skills in its description to pass, however
    # well the rest scores - two lucky keyword hits aren't a match.
    min_matched_skills: int = 3
    # Extra company boards on top of the built-in list (comma-separated slugs).
    extra_greenhouse_boards: str = ""
    extra_lever_boards: str = ""
    extra_ashby_boards: str = ""

    # --- Applying behavior ---
    headless_browser: bool = True  # Playwright headless mode for autofill/apply
    # Greenhouse/Lever require the *employer's* API key for POST applications, so
    # unauthenticated submission is rejected in practice. Off by default so every
    # job goes straight to autofill instead of burning a doomed request first.
    enable_api_submit: bool = False

    # --- Dashboard (app/api) ---
    # Loopback only by default: the dashboard exposes your resume and phone number.
    dashboard_host: str = "127.0.0.1"
    dashboard_port: int = 8000
    dashboard_allowed_hosts: str = "localhost,127.0.0.1,[::1]"

    # --- Pipeline safety ---
    ingest_deadline_seconds: int = 200  # stop resolving ATS upgrades after this long
    task_lock_ttl_seconds: int = 1800   # Redis lock TTL so a crashed worker can't block forever

    # --- Candidate resume master data ---
    resume_master_path: str = "resume_master.json"


settings = Settings()
