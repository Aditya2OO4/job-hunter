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

    # --- Applying behavior ---
    headless_browser: bool = True  # Playwright headless mode for autofill/apply

    # --- Candidate resume master data ---
    resume_master_path: str = "resume_master.json"


settings = Settings()
