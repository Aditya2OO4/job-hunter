# job-hunter

Personal automated job application pipeline for Aditya.

Pulls jobs from multiple platforms, scores each against your resume (skill
taxonomy + JD similarity), and for anything matching **50% or higher**:
generates a tailored resume (real bullets selected from your actual
experience, rephrased to mirror JD language - never fabricated), then
attempts to apply automatically. Where full automation isn't possible, it
autofills what it can and emails you to review/click submit, or just emails
you the link if nothing could be automated at all.

Every application is permanently linked to the exact resume version (bullets
+ wording + PDF) that was submitted, so if you get a callback you can always
pull up exactly what they saw.

## Pipeline

```
ingest (3 sources) -> de-dupe across sources -> resolve ATS upgrades
  -> score vs resume (50% gate) -> fit filters (seniority / years / location)
  -> tailor (select bullets -> LLM rewrite -> PDF)
  -> apply (api_submit -> autofill_review -> manual_needed)
  -> notify (email) -> DB record (always)
```

## Sources wired up

| Source | Method | Notes |
|---|---|---|
| Adzuna | API, keyword search | needs free API key |
| Jooble | API, keyword search | needs free API key |
| RemoteOK | API, public feed | no key needed |
| Greenhouse | API | reached automatically via URL detection on aggregator results |
| Lever | API | same - no company list needed, auto-detected |

Ashby, Workable, Naukri, LinkedIn, Indeed are designed-for but not yet
implemented (Naukri/LinkedIn need scraping with session handling; Indeed is
largely blocked by Cloudflare). Add them under `app/ingestion/` following the
same pattern as `adzuna.py` (normalize_job + fetch_jobs returning common dicts).

## Setup

```bash
cp .env.example .env
# fill in DATABASE_URL, REDIS_URL, ADZUNA_APP_ID/KEY, JOOBLE_API_KEY,
# GROQ_API_KEY, SMTP_* and NOTIFY_EMAIL_TO

pip install -r requirements.txt --break-system-packages
playwright install chromium   # needed for the autofill tier

# DB - creates tables and upgrades older DBs in place (idempotent, safe to re-run)
python bootstrap_db.py
# Optional, only if you want Alembic for future schema changes:
#   alembic stamp head   (after bootstrap_db.py; alembic/versions has no baseline migration)

# Run worker + scheduler (separate terminals or supervisor)
celery -A celery_worker worker --loglevel=info
celery -A celery_worker beat --loglevel=info
```

## Dashboard

```bash
python bootstrap_db.py        # once, and after pulling updates (adds new columns)
python run_dashboard.py       # http://127.0.0.1:8000
```

- **Overview**: pulled-to-applied funnel, jobs by source, applications per day, what is waiting for you.
- **Needs action**: jobs the pipeline couldn't submit. Open the posting, apply, then click **Mark applied**.
- **Applied**: every application with the resume it used, an editable applied date, notes, and CSV export.
- **All jobs**: everything pulled, with search, status/source/match/remote filters and sorting. Skipped jobs show why.
- **Resumes**: every tailored or uploaded resume, the bullets it contains (and the original wording), and where it was used.

Which resume an application used is `applications.resume_version_id`. When the pipeline auto-applies it is
recorded for you. When you apply yourself, **Mark applied** asks which resume you used: the tailored one for that
job, one from another job, or a PDF you upload. You can change it later from the job's details.

Security: the dashboard has no login because it binds to `127.0.0.1` only. Don't expose it (`DASHBOARD_HOST`)
on a shared network. It rejects unknown `Host` headers and requires a custom header on every write, so other
websites open in your browser can't drive it.

To look around without real data: `DATABASE_URL=sqlite:///demo.db python -m scripts.seed_demo`, then run the
dashboard with the same `DATABASE_URL` (the seeder refuses anything but SQLite).

## Before first run - fill in `resume_master.json`

- `candidate.email` - the address used on application forms (falls back to
  `NOTIFY_EMAIL_TO` if missing).
- `candidate.linkedin` is currently the placeholder `"LinkedIn"`. Replace it with
  your profile URL; until it is a real `https://` URL it is left off the resume
  and never typed into forms (a warning is logged).

## What decides whether a job gets applied to

1. **Score gate** (`MIN_MATCH_SCORE_TO_TAILOR`, default 0.50): skill hits (4 needed for
   full marks on short aggregator snippets, 6 on full job descriptions) blended with
   TF-IDF similarity.
2. **Fit filters** (`app/matching/filters.py`), applied on top of the score. Failing
   any of them marks the job `skipped` with the reason in `status_detail`:
   - `MAX_YEARS_EXPERIENCE` (default 2): JDs asking for more years are skipped.
   - `EXCLUDE_TITLE_KEYWORDS`: whole-word title match (senior, lead, manager, ...).
   - `ALLOWED_LOCATIONS`: comma-separated substrings; empty = anywhere. Remote always passes.
3. **Cross-source de-duplication**: the same company + title seen via Adzuna, Jooble
   and/or an ATS is stored and applied to once (`job_postings.dedup_key`).
4. **Apply threshold** (`MIN_MATCH_SCORE_TO_APPLY`, default 0.70): between the two
   thresholds you get a tailored resume and an email, but nothing is filled in for you.

## Reliability

- Each Celery task takes a Redis lock, so overlapping beat runs can't tailor or
  submit the same application twice. If Redis is unreachable the run is skipped
  (fail closed). The lock expires after `TASK_LOCK_TTL_SECONDS` if a worker dies.
- Ingestion stops resolving ATS upgrades after `INGEST_DEADLINE_SECONDS` (200s) but
  still scores and saves everything; each Greenhouse/Lever board is fetched once per run.
- The `ingest_and_score` result lists per-source counts (a source that errors shows
  `error: ...` instead of silently returning nothing).

## Tests

```bash
pip install -r requirements-dev.txt
playwright install chromium   # the autofill tests use a real headless browser; skipped without it
pytest
```

## Notes on email/SMTP

If using Microsoft 365 / Outlook for SMTP_USERNAME, basic SMTP auth is
disabled by default on most tenants (same issue you hit on the Encegen
chatbot) - you'll likely need an App Password or to enable SMTP AUTH for
the mailbox specifically.

## Notes on apply reliability

Greenhouse/Lever API submission targets the *baseline* required fields
(name, phone, resume). Many boards have additional custom required
questions - if a submission is rejected for that reason, the orchestrator
automatically falls back to the autofill tier rather than failing silently.

Caveat: both the Greenhouse Job Board API and the Lever postings API require
the *employer's* API key to accept a POST application, so unauthenticated
submissions from this tool are rejected in practice. Tier 1 is therefore **off by
default** (`ENABLE_API_SUBMIT=false`) and every job goes straight to autofill.
Only turn it on if you actually hold working credentials.

Autofill limitation: a Celery worker can't hand a live browser to a human, so the
browser is closed after filling the form. The email you get contains the apply
link, the tailored resume as a PDF **attachment**, and a screenshot path showing
what was filled - you re-enter the few fields on the real page.

The email used on applications (API submit and autofill alike) is `candidate.email`
in `resume_master.json` if set, otherwise `NOTIFY_EMAIL_TO`.

## Files of note

- `resume_master.json` - your single source of truth for all resume content.
  Edit this directly to add/update bullets, skills, or projects - the
  tailoring engine always pulls from here, never invents content.
- `app/matching/scorer.py` - the 50% gate logic
- `app/tailoring/orchestrator.py` - produces the permanent ResumeVersion record
- `app/applying/orchestrator.py` - the three-tier apply fallback
- `app/api/` and `app/web/` - the dashboard (FastAPI JSON API + a no-build static frontend)
