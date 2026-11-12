"""
Central configuration for job-hunter.
All secrets/keys come from environment variables (.env) - never hardcoded.
"""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- Database ---
    database_url: str = "postgresql+psycopg2://postgres:postgres@localhost:5432/job_hunter"

    # --- Celery / Redis ---
    redis_url: str = "redis://localhost:6379/0"

    # --- Job source API keys ---
    adzuna_app_id: str = ""
    adzuna_app_key: str = ""
    jooble_api_key: str = ""

    # --- LLM for tailoring (rewriting bullets / matching JD language) ---
    groq_api_key: str = ""
    llm_model: str = "llama-3.3-70b-versatile"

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
    # Comma-separated locations to accept (substring match). Empty = accept any.
    # Remote jobs are always accepted.
    allowed_locations: str = ""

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
