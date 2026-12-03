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
    # Comma-separated searches for Adzuna and Jooble; empty = the built-in list in ingestion/adzuna.py.
    search_terms: str = ""

    # --- LLM for tailoring (rewriting bullets / matching JD language) ---
    groq_api_key: str = ""
    # llama-3.3-70b-versatile was shut down on 2026-08-16 (Groq deprecations page); a dead
    # model now fails loudly in llm_rewriter. gpt-oss-20b is the cheaper alternative.
    llm_model: str = "openai/gpt-oss-120b"
    # gpt-oss models "think" before answering and those tokens count against output limits;
    # "low" keeps that to ~100-300 tokens. Ignored by non-gpt-oss models.
    llm_reasoning_effort: str = "low"
    # Token budget guards. Defaults are Groq's published FREE-plan limits for gpt-oss-120b
    # (30 req/min, 1,000 req/day, 8,000 tokens/min, 200,000 tokens/day); the daily budget keeps
    # a quarter of the day's tokens spare. Check yours at console.groq.com/settings/limits.
    groq_tpm_limit: int = 8000        # tokens per minute
    groq_rpm_limit: int = 30          # requests per minute
    groq_daily_token_budget: int = 150000  # stop calling the LLM for the day past this
    llm_jd_chars: int = 1800          # job-description characters sent per rewrite call
    llm_max_bullets: int = 8          # most JD-relevant bullets reworded per job (resume has ~21)
    llm_reasoning_allowance: int = 400  # extra tokens assumed per call for the model's thinking
    llm_max_output_tokens: int = 2000  # thinking + the JSON for llm_max_bullets bullets; too low cuts the reply off
    llm_usage_path: str = "groq_usage.json"  # local daily usage counter

    # --- Email notifications (manual-action-needed alerts) ---
    smtp_host: str = "smtp.office365.com"
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    notify_email_to: str = ""
    # "each" = one email per job the moment it needs you; "digest" = hold those back and send
    # one summary a day (see app/notify/digest.py). The digest goes out at digest_time_utc
    # (HH:MM, UTC - the default 03:30 is 09:00 in India) with up to digest_max_attachments resumes.
    notify_mode: str = "each"
    digest_time_utc: str = "03:30"
    digest_max_attachments: int = 8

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
    # Soft cap on how many of those picks may come from one source, so a high-volume feed
    # (Adzuna returns hundreds) can't crowd out company boards. Unused slots are backfilled
    # by the next best jobs, so the cap never leaves a run short. 0 = no cap.
    max_jobs_per_source: int = 8
    # Below-threshold jobs worth keeping visible in the dashboard (best N by score).
    max_near_misses_saved: int = 30
    # --- Which roles count (all regexes are case-insensitive, matched against the job title) ---
    # TARGET titles are in your field and always pass the title check: AI / ML / LLM / GenAI /
    # NLP, data scientist, Python, backend, forward deployed engineer (FDE).
    target_title_pattern: str = (
        r"\bai\b|artificial intelligence|machine learning|\bml\b|\bllms?\b|\bgen[- ]?ai\b|generative|\bnlp\b|"
        r"deep learning|computer vision|reinforcement learning|\bmlops\b|\bagentic\b|data scien|applied scien|"
        r"research (engineer|scientist)|python|back[- ]?end|server[- ]side|forward[- ]deployed|\bfde\b"
    )
    # GENERIC titles ("Software Engineer", "Developer", "Solutions Engineer", "Intern") are kept
    # only if the job description itself points at your field (at least MIN_GENERIC_JD_HITS
    # distinct generic_jd_pattern terms - one stray "API" doesn't make a job yours).
    generic_title_pattern: str = (
        r"software (engineer|developer)|\bsde\b|\bswe\b|developer|engineer|programmer|"
        r"solutions? engineer|customer engineer|implementation|\bintern\b|internship|trainee|graduate|"
        r"data engineer"
    )
    generic_jd_pattern: str = (
        r"python|back[- ]?end|\bapis?\b|fastapi|django|flask|machine learning|\bml\b|\bllms?\b|\bnlp\b|"
        r"generative|deep learning|\bai\b"
    )
    # Title words that rule a job out even if it also says "Python" or "AI": other
    # specialities, non-engineering jobs, and gig/contest/tutoring listings.
    offtopic_title_keywords: str = (
        "dba,database administrator,android,ios,mobile,frontend,front-end,ui,ux,designer,design engineer,qa,sdet,tester,"
        "devops,sre,site reliability,security,network,firmware,embedded,hardware,support,sales,marketing,recruiter,"
        "test,testing,assurance,analyst,"
        "expert,trainer,tutor,annotator,annotation,labeler,reviewer,competitor,competitive,freelance,instructor,teacher"
    )
    # A job needs at least this many of your skills in its description to pass, however
    # well the rest scores - two lucky keyword hits aren't a match.
    min_matched_skills: int = 3
    min_generic_jd_hits: int = 2
    # Extra company boards on top of the built-in list (comma-separated slugs).
    extra_greenhouse_boards: str = ""
    extra_lever_boards: str = ""
    extra_ashby_boards: str = ""
    extra_smartrecruiters_boards: str = ""

    # --- Applying behavior ---
    headless_browser: bool = True  # Playwright headless mode for autofill/apply
    # Greenhouse/Lever require the *employer's* API key for POST applications, so
    # unauthenticated submission is rejected in practice. Off by default so every
    # job goes straight to autofill instead of burning a doomed request first.
    enable_api_submit: bool = False
    # Fill AND submit Greenhouse/Lever application forms in a browser when nothing is left
    # that needs a human (no CAPTCHA, no required questions we cannot answer). Counted as
    # applied only when the page confirms it. Anything else falls back to autofill + email.
    auto_submit: bool = False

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
