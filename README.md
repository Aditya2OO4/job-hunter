# job-hunter

Personal job-search pipeline: pulls fresh jobs from keyless public sources, filters them
to what you can realistically get, scores each against your resume, and tailors a resume
for the best few - spending as little LLM budget as possible.

```
pull 8 sources in parallel -> drop duplicates and jobs already saved
  -> cheap filters (title, age <= 14 days, place, years asked)
  -> resolve aggregator links to their ATS page -> score vs resume
  -> keep the best MAX_JOBS_PER_RUN (15) -> save -> tailor resumes (Groq) -> dashboard
```

## Quick start (Windows / PowerShell)

```powershell
# 1. Database + Redis (Docker Desktop must be running)
docker compose up -d
docker compose ps                       # both should say "healthy"

# 2. Python environment
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env                  # then put GROQ_API_KEY in .env (optional for pulling)

# 3. Pull jobs
python -m scripts.pull_jobs --dry-run   # look first: nothing is saved
python -m scripts.pull_jobs             # save the best 15 new jobs (creates the tables on first run)
python -m scripts.pull_jobs --tailor    # ...and generate tailored resumes (this is the only step that uses Groq)

# 4. Browse them
python run_dashboard.py                 # http://127.0.0.1:8000
```

`--explain` shows, for every job, which skills matched, which are missing, and the
experience/education parts of the score - use it to judge whether the filters and the 50%
gate are set where you want them.

### The database

`docker-compose.yml` runs Postgres 16 and Redis 7, both bound to `127.0.0.1` only.

| | |
|---|---|
| Postgres | `localhost:5433`, user `postgres`, password `postgres`, database `job_hunter` |
| Redis | `localhost:6379` |

Postgres uses host port **5433**, not 5432, because a Postgres installed directly on
Windows normally owns 5432 and the two would collide. `DATABASE_URL` in `.env.example`
already points at 5433.

```powershell
docker compose stop            # stop, keep your data
docker compose up -d           # start again
docker compose down -v         # stop AND delete all data (fresh start)
docker exec -it job-hunter-db psql -U postgres -d job_hunter     # SQL shell
```

Redis is only needed for the Celery scheduler. `scripts.pull_jobs` and the dashboard run
without it.

## Where jobs come from

Everything except Adzuna and Jooble needs no API key. These are public APIs or feeds intended for
this use; every keyless call goes through a disk cache (`.cache/`, 3-6 h) so reruns don't hammer
free services.

| Source | What it gives you |
|---|---|
| **Company boards** - 45 Greenhouse, 8 Lever, 12 Ashby, 6 SmartRecruiters boards of companies with Indian offices (Razorpay, CRED, Paytm, Meesho, Databricks, GitLab, Stripe, Okta, Bosch, Freshworks, ServiceNow, ...) | On-site/hybrid roles in Pune, Mumbai, Hyderabad, Bengaluru etc., with the full description and real publish date |
| Himalayas | Remote roles, searched for python / ML / AI / LLM / backend / forward deployed engineer |
| Remotive, Jobicy, We Work Remotely, RemoteOK | Remote roles with the region the employer will hire from |
| Adzuna, Jooble (optional) | Keyword search across Indian job sites. Free signup, key goes in `.env`; skipped without one. Adzuna is by far the biggest source (~650 jobs in a typical pull) |

Add companies with `EXTRA_GREENHOUSE_BOARDS` / `EXTRA_LEVER_BOARDS` / `EXTRA_ASHBY_BOARDS` /
`EXTRA_SMARTRECRUITERS_BOARDS` (the slug is the last part of their careers URL:
`boards.greenhouse.io/<slug>`, `jobs.lever.co/<slug>`, `jobs.ashbyhq.com/<slug>`,
`jobs.smartrecruiters.com/<CompanyId>` - case-sensitive). Check a slug works with
`https://boards-api.greenhouse.io/v1/boards/<slug>/jobs`.

### Adzuna and Jooble keys

Adzuna: register at <https://developer.adzuna.com/> and put the two values in `.env`
(`ADZUNA_APP_ID`, `ADZUNA_APP_KEY`). Jooble: <https://jooble.org/api/about> gives `JOOBLE_API_KEY`.
Both search India. `SEARCH_TERMS` (comma-separated) replaces the built-in list of AI/ML/Python/backend/FDE
searches. They return short snippets, so the score is scaled down when a snippet names fewer than four
skills; a link that points at a Greenhouse or Lever page is upgraded to the full description first.

A wrong key does not look like an empty day: the run summary (`per_source`, printed by `scripts.pull_jobs`
and stored with each pull run) shows `error: Adzuna rejected the credentials (HTTP 401) ...` for that source
while the others carry on.

Not used, on purpose: **Naukri** returns an empty JS shell to scripts (bot-protected),
**Internshala** forbids its job-detail pages in `robots.txt`, **LinkedIn/Indeed** forbid
automated access. Adzuna and Jooble already aggregate many Indian boards legitimately.

## What gets through

1. **Role**: the title must be in your field. Always accepted: AI / AI-ML / ML / LLM / GenAI / NLP,
   data scientist, Python developer, backend engineer, forward deployed engineer (FDE)
   (`TARGET_TITLE_PATTERN`). Generic titles - "Software Engineer", "Developer", "Solutions Engineer",
   "Intern" - are kept only if the description itself mentions Python, backend, APIs or ML/AI work.
   Rejected outright: senior/lead/manager titles, other specialities (DBA, mobile, frontend, DevOps/SRE,
   security, QA/testing, analyst, support, sales ...) and gig/contest listings ("expert", "trainer", "competitor") -
   `OFFTOPIC_TITLE_KEYWORDS`. Jobs that require a master's/PhD with no bachelor's option are dropped too.
2. **Fresh**: posted within `MAX_JOB_AGE_DAYS` (14). A posting with no date at all is kept.
3. **Place**:
   - **Remote**: accepted from anywhere in the world, unless the employer limits it to a region
     that excludes India ("US only", "Europe"). `REMOTE_WORLDWIDE_ONLY=false` turns that check off.
   - **On-site / hybrid**: must be in India (`ALLOWED_LOCATIONS`, default India + the major cities).
     Pune, Mumbai, Hyderabad and Bengaluru (`PRIORITY_LOCATIONS`) rank first when more than 15 pass.
4. **Experience**: JDs stating more than `MAX_YEARS_EXPERIENCE` (2) years are dropped. "0-2 years" passes.
5. **Score >= 50%** and at least `MIN_MATCHED_SKILLS` (3) of your skills found in the description.
6. **Only the best 15** (`MAX_JOBS_PER_RUN`) are saved per run. The rest are left unsaved so the
   next run offers them again; jobs already saved are never re-scored or re-tailored. No more than
   `MAX_JOBS_PER_SOURCE` (8) of them come from one source while other jobs are waiting, so Adzuna's
   volume can't crowd out company boards; unused slots are backfilled in rank order.

A run reports what each stage dropped (`rejected_by_filter`) so you can see which filter is
doing the work. Near-misses (30-49%) are saved as *skipped* with the reason, so the
dashboard shows what the threshold is turning away.

## How a job is scored

The same method as the TalentBridge Resume Analyzer - its 880-skill taxonomy and skill
relations (FastAPI implies Python, REST, backend ...) - but with every LLM call removed, so
scoring is free, instant and repeatable:

| Part | Weight | |
|---|---|---|
| Skills | 0.43 | 80% required-skill coverage + 20% preferred-skill coverage |
| Experience | 0.42 | your years / years the JD asks for (only when it states a minimum above 0) |
| Education | 0.15 | your degree satisfies the JD's degree line (only when it names one) |

Parts a JD doesn't mention are switched off and the weights renormalised. Required vs
preferred is decided by section headings ("Requirements", "Nice to have", "Benefits" is
ignored) and cues like "a plus". Differences from the analyzer, each fixing a failure seen
on real JDs: skill lookup is by phrase so `C++`, `C#` and `.NET` actually match; ambiguous
aliases (`do`, `cv`, `make`, `go`, `r`) don't turn ordinary words into skills; links in the
text are ignored; and skill coverage is scaled down for descriptions that name fewer than 4
skills, so a one-line snippet saying "Python developer" can't score 100%.

Your `excluded_explicit` list in `resume_master.json` (JavaScript, Java, C/C++, frontend
frameworks, cybersecurity) is never claimed as a skill.

## Groq usage

Scoring uses no LLM. Groq is called **once per tailored job**, to swap a few words in the 8 resume
bullets most relevant to that job for the job description's own vocabulary. Everything else keeps
your wording. Each rewrite is checked and rejected (the original is kept) if it adds a technology or
number, makes the bullet longer, or imports more than two words from the job description - so it can't
claim things your resume doesn't.

**Model:** `openai/gpt-oss-120b`. Groq shut down `llama-3.3-70b-versatile` on 2026-08-16
([deprecations](https://console.groq.com/docs/deprecations)); if `LLM_MODEL` ever points at a retired
model the run logs a clear `ERROR` instead of quietly doing nothing. `openai/gpt-oss-20b` is a cheaper
alternative, and `qwen/qwen3.8-27b` also works on the free plan.

**Free-plan limits** for these models ([Groq rate limits](https://console.groq.com/docs/rate-limits)):
30 requests/min, 1,000 requests/day, **8,000 tokens/min, 200,000 tokens/day**.

**Measured cost:** about 1,900 tokens per tailored job (checked with a real call), so a full run of
15 jobs is about 29,000 tokens - around 14% of the day's allowance, ~4 jobs a minute. Capped three ways:

- only jobs that passed every filter and made the top 15 are tailored;
- each call sends at most `LLM_JD_CHARS` (1800) characters of plain-text JD and the `LLM_MAX_BULLETS` (8)
  most relevant bullets;
- `app/core/llm_budget.py` stays under the per-minute limits (it waits rather than getting a 429, and honours
  Groq's `retry-after`) and stops calling the LLM once `GROQ_DAILY_TOKEN_BUDGET` (150,000) is spent for the
  day - tailoring then uses your original bullets. Usage is counted in `groq_usage.json`.

gpt-oss models think before answering and that counts as output, so `LLM_REASONING_EFFORT=low` and
`LLM_MAX_OUTPUT_TOKENS=2000` matter: too low a cap cuts the reply off and wastes the call.

## Scheduling (optional)

```powershell
celery -A celery_worker worker --loglevel=info --pool=solo     # Windows needs --pool=solo
celery -A celery_worker beat --loglevel=info
```

Ingestion runs every 6 hours (15 jobs max each); tailoring and applying poll every 15 minutes.
Each task takes a Redis lock so overlapping runs can't tailor or submit the same job twice.

### Emails: one per job, or a daily digest

By default (`NOTIFY_MODE=each`) you get an email the moment a job needs your click. Set
`NOTIFY_MODE=digest` to hold those back: beat then sends one summary a day at `DIGEST_TIME_UTC`
(default `03:30`, which is 09:00 in India) listing every job that needs you plus anything the
pipeline submitted, best match first, with up to `DIGEST_MAX_ATTACHMENTS` (8) tailored resumes
attached. Jobs are marked as emailed only after the mail goes out, so a failed send is retried
in the next digest. Needs `SMTP_USERNAME` and `NOTIFY_EMAIL_TO`, like the per-job emails.

## Dashboard

```powershell
python run_dashboard.py       # http://127.0.0.1:8000
```

- **Overview**: pulled-to-applied funnel, jobs by source, applications per day, what is waiting for you.
- **Needs action**: jobs the pipeline couldn't submit. Open the posting, apply, then click **Mark applied**.
- **Applied**: every application with the resume it used, an editable applied date, notes, and CSV export.
- **All jobs**: everything saved, with search, status/source/match/remote filters. Skipped jobs show why.
- **Resumes**: every tailored or uploaded resume, its bullets (and original wording), and where it was used.
- **Pulls**: one row per pull. Open one to see every job it found in your field (picked for tailoring,
  passed but over the cap, or under the threshold) with a link to apply by hand, plus how many jobs
  each source returned. A source that failed (bad key, blocked feed) is flagged in red.
  **Tailor resume** on a row saves a job that was over the cap (its text is kept for
  `MAX_JOB_AGE_DAYS`, after which only the posting link remains), makes its resume with the same
  one Groq call as a normal run, and opens it. Asking again returns the existing resume.

Opening a job also shows its **History**: every step the application went through (matched,
tailored, emailed, applied, undone...) with the reason and when, newest first. It is written
automatically on every status change, so it covers the pipeline and your own clicks alike.

Which resume an application used is `applications.resume_version_id`. When you apply
yourself, **Mark applied** asks which resume you used: the tailored one, one from another
job, or a PDF you upload.

Security: no login, because it binds to `127.0.0.1` only. Don't expose it (`DASHBOARD_HOST`)
on a shared network. It rejects unknown `Host` headers and requires a custom header on every
write, so other websites open in your browser can't drive it.

To look around without real data: `DATABASE_URL=sqlite:///demo.db python -m scripts.seed_demo`.

## Before you apply anywhere - fill in `resume_master.json`

- `candidate.email` - the address used on application forms (falls back to `NOTIFY_EMAIL_TO`).
- `candidate.linkedin` is still the placeholder `"LinkedIn"`. Replace it with your profile URL;
  until it is a real `https://` URL it is left off the resume and never typed into forms.

## Applying

Tailored jobs scoring >= `MIN_MATCH_SCORE_TO_APPLY` (70%) go to browser autofill; the others get
the link and tailored resume by email without anything being filled in. A Celery worker can't
hand a live browser to a human, so the browser closes after filling: the email contains the
apply link, the resume PDF and a screenshot path, and you re-enter the few fields on the real
page. Greenhouse/Lever API submission is **off** (`ENABLE_API_SUBMIT=false`): both need the
employer's API key. If using Microsoft 365 for SMTP, basic auth is usually disabled - use an
App Password or enable SMTP AUTH for the mailbox.

## Tests

```powershell
pip install -r requirements-dev.txt
playwright install chromium     # the dashboard/autofill tests drive a real headless browser; skipped without it
pytest
```

GitHub Actions runs the same suite (browser tests included) on every push and pull request.

## Files of note

- `scripts/pull_jobs.py` - the one-command run (`--dry-run`, `--explain`, `--tailor`, `--limit`, `--rescan`)
- `app/ingestion/orchestrator.py` - the pipeline and its order of stages
- `app/ingestion/company_boards.py`, `remote_boards.py` - the keyless sources
- `app/matching/skills.py`, `scorer.py`, `filters.py` - skill extraction, scoring, fit filters
- `app/core/llm_budget.py` - Groq pacing and daily budget
- `app/notify/` - per-job emails (`email_notifier.py`) and the daily digest (`digest.py`)
- `app/models/job.py` - tables, plus the hook that records the application history
- `resume_master.json` - your single source of truth for resume content; tailoring only ever
  selects and rewords what is in here
