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
ingest (10 sources) -> resolve ATS upgrades -> score vs resume (50% gate)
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

# DB
alembic revision --autogenerate -m "init"
alembic upgrade head

# Run worker + scheduler (separate terminals or supervisor)
celery -A celery_worker worker --loglevel=info
celery -A celery_worker beat --loglevel=info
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
submissions from this tool will usually be rejected and fall through to the
autofill tier. Treat Tier 1 as best-effort.

The email used on applications is `candidate.email` in `resume_master.json`
if set, otherwise `NOTIFY_EMAIL_TO`.

## Files of note

- `resume_master.json` - your single source of truth for all resume content.
  Edit this directly to add/update bullets, skills, or projects - the
  tailoring engine always pulls from here, never invents content.
- `app/matching/scorer.py` - the 50% gate logic
- `app/tailoring/orchestrator.py` - produces the permanent ResumeVersion record
- `app/applying/orchestrator.py` - the three-tier apply fallback
