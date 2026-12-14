# job-hunter

A personal job-search pipeline. It pulls fresh jobs from public sources, keeps the ones you
can realistically get, scores each against your resume, and tailors a resume for the best
few while spending as little LLM budget as possible.

```
pull 8 sources in parallel -> drop duplicates and jobs already saved
  -> cheap filters (title, age <= 14 days, place, years asked)
  -> resolve aggregator links to their ATS page -> score vs resume
  -> keep the best MAX_JOBS_PER_RUN (15) -> save -> tailor resumes (Groq) -> dashboard
```

## Highlights

- **Free, repeatable scoring.** Matching uses a skill taxonomy and no LLM.
- **Guarded tailoring.** Rewrites that add a technology or number are rejected.
- **Budget-aware LLM use.** One Groq call per tailored job, with pacing and a daily cap.
- **Mostly keyless.** Only Adzuna and Jooble need API keys to pull jobs.
- **Local dashboard.** Funnel, application history and the resume used for each application.

## Contents

- [Quick start](#quick-start-windows--powershell)
- [Set up your resume](#set-up-your-resume)
- [Job sources](#job-sources)
- [Filtering](#filtering)
- [Scoring](#scoring)
- [Resume tailoring and Groq usage](#resume-tailoring-and-groq-usage)
- [Applying](#applying)
- [Scheduling and email](#scheduling-and-email)
- [Dashboard](#dashboard)
- [Configuration](#configuration)
- [Tests](#tests)
- [Project layout](#project-layout)

## Quick start (Windows / PowerShell)


You need Python and Docker Desktop (running).

```powershell
# 1. Database + Redis
docker compose up -d
docker compose ps                       # both should say "healthy"

# 2. Python environment
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env                  # add GROQ_API_KEY to .env (not needed just to pull)

# 3. Pull jobs
python -m scripts.pull_jobs --dry-run   # look first: nothing is saved
python -m scripts.pull_jobs             # save the best 15 new jobs (creates the tables on first run)
python -m scripts.pull_jobs --tailor    # ...and generate tailored resumes with Groq

# 4. Browse them
python run_dashboard.py                 # http://127.0.0.1:8000
```

Add `--explain` to see, for every job, which skills matched, which are missing, and the
experience and education parts of the score. Use it to judge whether the filters and the 50%
threshold are set where you want them.

### Database

`docker-compose.yml` runs Postgres 16 and Redis 7, both bound to `127.0.0.1` only.

| Service | Connection |
|---|---|
| Postgres | `localhost:5433`, user `postgres`, password `postgres`, database `job_hunter` |
| Redis | `localhost:6379` |

Postgres uses host port **5433** because a Postgres installed directly on Windows normally
owns 5432. `DATABASE_URL` in `.env.example` already points at 5433.

```powershell
docker compose stop            # stop, keep your data
docker compose up -d           # start again
docker compose down -v         # stop AND delete all data (fresh start)
docker exec -it job-hunter-db psql -U postgres -d job_hunter     # SQL shell
```

Redis is only needed for the Celery scheduler. `scripts.pull_jobs` and the dashboard run
without it.

## Set up your resume

`resume_master.json` is the single source of truth for resume content. Tailoring only ever
selects and rewords what is in it. Before applying anywhere, set:

- `candidate.email`: the address used on application forms (falls back to `NOTIFY_EMAIL_TO`).
- `candidate.linkedin`: your profile URL. Until it is a real `https://` URL (not the
  `"LinkedIn"` placeholder), it is left off the resume and never typed into forms.

Skills in its `excluded_explicit` list (JavaScript, Java, C/C++, frontend frameworks,
cybersecurity) are never claimed.

## Job sources

Everything except Adzuna and Jooble works without an API key. These are public APIs or feeds
intended for this use. Every keyless call goes through a disk cache (`.cache/`, 3-6 h) so
reruns don't hammer free services.

| Source | What it gives you |
|---|---|
| **Company boards**: 45 Greenhouse, 8 Lever, 12 Ashby and 6 SmartRecruiters boards of companies with Indian offices (Razorpay, CRED, Paytm, Meesho, Databricks, GitLab, Stripe, Okta, Bosch, Freshworks, ServiceNow, ...) | On-site/hybrid roles in Pune, Mumbai, Hyderabad, Bengaluru etc., with the full description and real publish date |
| Himalayas | Remote roles, searched for python / ML / AI / LLM / backend / forward deployed engineer |
| Remotive, Jobicy, We Work Remotely, RemoteOK | Remote roles with the region the employer will hire from |
| Adzuna, Jooble (optional) | Keyword search across Indian job sites. Free signup; skipped without a key. Adzuna is by far the biggest source (~650 jobs in a typical pull) |

### Adding company boards

Use `EXTRA_GREENHOUSE_BOARDS`, `EXTRA_LEVER_BOARDS`, `EXTRA_ASHBY_BOARDS` or
`EXTRA_SMARTRECRUITERS_BOARDS`. The slug is the last part of the careers URL and is
case-sensitive:

- `boards.greenhouse.io/<slug>`
- `jobs.lever.co/<slug>`
- `jobs.ashbyhq.com/<slug>`
- `jobs.smartrecruiters.com/<CompanyId>`

To check a Greenhouse slug, open `https://boards-api.greenhouse.io/v1/boards/<slug>/jobs`.

### Adzuna and Jooble keys

- **Adzuna:** register at <https://developer.adzuna.com/> and set `ADZUNA_APP_ID` and
  `ADZUNA_APP_KEY` in `.env`.
- **Jooble:** <https://jooble.org/api/about> gives you `JOOBLE_API_KEY`.

Both search India. `SEARCH_TERMS` (comma-separated) replaces the built-in list of
AI/ML/Python/backend/FDE searches. Both return short snippets, so the score is scaled down
when a snippet names fewer than four skills. A link that points at a Greenhouse or Lever page
is upgraded to the full description first.

A wrong key does not look like an empty day: the run summary (`per_source`, printed by
`scripts.pull_jobs` and stored with each pull run) shows an error such as
`error: Adzuna rejected the credentials (HTTP 401) ...` while the other sources carry on.

### Sources not used, on purpose

- **Naukri** returns an empty JS shell to scripts (bot-protected).
- **Internshala** forbids its job-detail pages in `robots.txt`.
- **LinkedIn and Indeed** forbid automated access.

Adzuna and Jooble already aggregate many Indian boards legitimately.

## Filtering

1. **Role:** the title must be in your field.
   - Always accepted: AI / AI-ML / ML / LLM / GenAI / NLP, data scientist, Python developer,
     backend engineer, forward deployed engineer (FDE) (`TARGET_TITLE_PATTERN`).
   - Generic titles ("Software Engineer", "Developer", "Solutions Engineer", "Intern") are
     kept only if the description mentions Python, backend, APIs or ML/AI work.
   - Rejected outright: senior/lead/manager titles, other specialities (DBA, mobile,
     frontend, DevOps/SRE, security, QA/testing, analyst, support, sales ...) and gig or
     contest listings ("expert", "trainer", "competitor"), via `OFFTOPIC_TITLE_KEYWORDS`.
   - Jobs requiring a master's or PhD with no bachelor's option are dropped.
2. **Fresh:** posted within `MAX_JOB_AGE_DAYS` (14). A posting with no date is kept.
3. **Place:**
   - **Remote:** accepted from anywhere unless the employer limits it to a region that
     excludes India ("US only", "Europe"). `REMOTE_WORLDWIDE_ONLY=false` turns this check off.
   - **On-site / hybrid:** must be in India (`ALLOWED_LOCATIONS`, default India plus the major
     cities). `PRIORITY_LOCATIONS` (Pune, Mumbai, Hyderabad, Bengaluru) rank first when more
     than 15 jobs pass.
4. **Experience:** JDs asking for more than `MAX_YEARS_EXPERIENCE` (2) years are dropped.
   "0-2 years" passes.
5. **Match:** score of at least 50% and at least `MIN_MATCHED_SKILLS` (3) of your skills
   found in the description.
6. **Cap:** only the best `MAX_JOBS_PER_RUN` (15) are saved per run.
   - The rest stay unsaved, so the next run offers them again.
   - Saved jobs are never re-scored or re-tailored.
   - No more than `MAX_JOBS_PER_SOURCE` (8) come from one source while other jobs are
     waiting, so Adzuna's volume can't crowd out company boards. Unused slots are backfilled
     in rank order.

Each run reports what every stage dropped (`rejected_by_filter`). Near-misses (30-49%) are
saved as *skipped* with the reason, so the dashboard shows what the threshold is turning away.

## Scoring

The method follows the TalentBridge Resume Analyzer (its 880-skill taxonomy and skill
relations, for example FastAPI implies Python, REST and backend), with every LLM call
removed. Scoring is free, instant and repeatable.

| Part | Weight | How it is measured |
|---|---|---|
| Skills | 0.43 | 80% required-skill coverage + 20% preferred-skill coverage |
| Experience | 0.42 | Your years / years the JD asks for (only when it states a minimum above 0) |
| Education | 0.15 | Whether your degree satisfies the JD's degree line (only when it names one) |

Parts a JD doesn't mention are switched off and the weights renormalised. Required versus
preferred is decided by section headings ("Requirements", "Nice to have"; "Benefits" is
ignored) and cues like "a plus".

Differences from the analyzer, each fixing a failure seen on real JDs:

- Skills are looked up by phrase, so `C++`, `C#` and `.NET` match.
- Ambiguous aliases (`do`, `cv`, `make`, `go`, `r`) don't turn ordinary words into skills.
- Links in the text are ignored.
- Skill coverage is scaled down for descriptions naming fewer than four skills, so a one-line
  snippet saying "Python developer" can't score 100%.

## Resume tailoring and Groq usage

Scoring uses no LLM. Groq is called **once per tailored job** to swap a few words, in the 8
resume bullets most relevant to that job, for the job description's own vocabulary.
Everything else keeps your wording.

Each rewrite is checked. The original bullet is kept if the rewrite adds a technology or
number, makes the bullet longer, or imports more than two words from the job description.

**Model:** `openai/gpt-oss-120b`. Groq shut down `llama-3.3-70b-versatile` on 2026-08-16
([deprecations](https://console.groq.com/docs/deprecations)). If `LLM_MODEL` points at a
retired model, the run logs a clear `ERROR` instead of quietly doing nothing.
`openai/gpt-oss-20b` is a cheaper alternative, and `qwen/qwen3.8-27b` also works on the free
plan.

**Free-plan limits** for these models ([Groq rate limits](https://console.groq.com/docs/rate-limits)):
30 requests/min, 1,000 requests/day, **8,000 tokens/min, 200,000 tokens/day**.

**Measured cost:** about 1,900 tokens per tailored job (checked with a real call). A full run
of 15 jobs is about 29,000 tokens, around 14% of the daily allowance, at about 4 jobs a minute.

Usage is capped three ways:

- Pipeline runs tailor only jobs that passed every filter and made the top 15.
- Each call sends at most `LLM_JD_CHARS` (1800) characters of plain-text JD and the
  `LLM_MAX_BULLETS` (8) most relevant bullets.
- `app/core/llm_budget.py` stays under the per-minute limits (it waits to avoid a 429 and
  honours Groq's `retry-after`) and stops calling the LLM once `GROQ_DAILY_TOKEN_BUDGET`
  (150,000) is spent for the day. Tailoring then uses your original bullets. Usage is counted
  in `groq_usage.json`.

gpt-oss models think before answering and that counts as output, so `LLM_REASONING_EFFORT=low`
and `LLM_MAX_OUTPUT_TOKENS=2000` matter. Too low a cap cuts the reply off and wastes the call.

## Applying

- Tailored jobs scoring at least `MIN_MATCH_SCORE_TO_APPLY` (70%) go to browser autofill.
- Other tailored jobs are emailed with the link and tailored resume, without filling anything.
- A Celery worker can't hand a live browser to a human, so the browser closes after filling.
  The email contains the apply link, the resume PDF and a screenshot path, and you re-enter
  the few fields on the real page.
- Greenhouse/Lever API submission is **off** (`ENABLE_API_SUBMIT=false`) because both need
  the employer's API key.
- Microsoft 365 usually disables basic SMTP auth. Use an App Password or enable SMTP AUTH for
  the mailbox.

## Scheduling and email

Scheduling is optional.

```powershell
celery -A celery_worker worker --loglevel=info --pool=solo     # Windows needs --pool=solo
celery -A celery_worker beat --loglevel=info
```

Ingestion runs every 6 hours (15 jobs max each). Tailoring and applying poll every 15
minutes. Each task takes a Redis lock so overlapping runs can't tailor or submit the same job
twice.

By default (`NOTIFY_MODE=each`) you get an email the moment a job needs your click. With
`NOTIFY_MODE=digest`, beat instead sends one summary a day at `DIGEST_TIME_UTC` (default
`03:30`, which is 09:00 in India). It lists every job that needs you plus anything the
pipeline submitted, best match first, with up to `DIGEST_MAX_ATTACHMENTS` (8) tailored
resumes attached. Jobs are marked as emailed only after the mail goes out, so a failed send
is retried in the next digest.

Both modes need `SMTP_USERNAME` and `NOTIFY_EMAIL_TO`.

## Dashboard

```powershell
python run_dashboard.py       # http://127.0.0.1:8000
```

| Page | What it shows |
|---|---|
| Overview | Pulled-to-applied funnel, jobs by source, applications per day, what is waiting for you |
| Needs action | Jobs the pipeline couldn't submit. Open the posting, apply, then click **Mark applied** |
| Applied | Every application with the resume used, an editable applied date, notes and CSV export |
| All jobs | Everything saved, with search and status/source/match/remote filters. Skipped jobs show why |
| Resumes | Every tailored or uploaded resume, its bullets (and original wording) and where it was used |
| Pulls | One row per pull (details below) |

**Pulls:** open a row to see every job it found in your field (picked for tailoring, passed
but over the cap, or under the threshold) with a link to apply by hand, plus how many jobs
each source returned. A failed source (bad key, blocked feed) is flagged in red.
**Tailor resume** on a row saves a job that was over the cap, makes its resume with one Groq
call as in a normal run, and opens it. Its text is kept for `MAX_JOB_AGE_DAYS`, after which
only the posting link remains. Asking again returns the existing resume.

**History:** opening a job shows every step the application went through (matched, tailored,
emailed, applied, undone...) with the reason and time, newest first. It is written
automatically on every status change, from both the pipeline and your own clicks.

The resume an application used is `applications.resume_version_id`. When you apply yourself,
**Mark applied** asks which one: the tailored resume, one from another job, or a PDF you
upload.

**Security:** there is no login because it binds to `127.0.0.1` only. Don't expose it
(`DASHBOARD_HOST`) on a shared network. It rejects unknown `Host` headers and requires a
custom header on every write, so other websites open in your browser can't drive it.

To look around without real data:

```powershell
$env:DATABASE_URL = "sqlite:///demo.db"
python -m scripts.seed_demo
python run_dashboard.py
Remove-Item Env:DATABASE_URL            # after stopping the dashboard
```

## Configuration

Main environment settings.

| Variable | Default | Purpose |
|---|---|---|
| `MAX_JOB_AGE_DAYS` | 14 | Oldest posting accepted |
| `MAX_YEARS_EXPERIENCE` | 2 | Highest experience requirement accepted |
| `MIN_MATCHED_SKILLS` | 3 | Skills that must appear in the description |
| `MAX_JOBS_PER_RUN` | 15 | Jobs saved per run |
| `MAX_JOBS_PER_SOURCE` | 8 | Per-source cap while other jobs are waiting |
| `MIN_MATCH_SCORE_TO_APPLY` | 70% | Threshold for browser autofill |
| `LLM_MODEL` | `openai/gpt-oss-120b` | Groq model for tailoring |
| `LLM_JD_CHARS` | 1800 | JD characters sent per call |
| `LLM_MAX_BULLETS` | 8 | Resume bullets sent per call |
| `GROQ_DAILY_TOKEN_BUDGET` | 150000 | Daily token cap |
| `NOTIFY_MODE` | `each` | `each` or `digest` |
| `DIGEST_TIME_UTC` | `03:30` | Daily digest time |
| `DIGEST_MAX_ATTACHMENTS` | 8 | Resumes attached to a digest |
| `ENABLE_API_SUBMIT` | `false` | Greenhouse/Lever API submission |

## Tests

```powershell
pip install -r requirements-dev.txt
playwright install chromium     # dashboard/autofill tests drive a headless browser; skipped without it
pytest
```

GitHub Actions runs the same suite (browser tests included) on every push and pull request.

## Project layout

| Path | What it does |
|---|---|
| `scripts/pull_jobs.py` | One-command run (`--dry-run`, `--explain`, `--tailor`, `--limit`, `--rescan`) |
| `app/ingestion/orchestrator.py` | The pipeline and its order of stages |
| `app/ingestion/company_boards.py`, `remote_boards.py` | Keyless sources |
| `app/matching/skills.py`, `scorer.py`, `filters.py` | Skill extraction, scoring, fit filters |
| `app/core/llm_budget.py` | Groq pacing and daily budget |
| `app/notify/` | Per-job emails (`email_notifier.py`) and daily digest (`digest.py`) |
| `app/models/job.py` | Tables, plus the hook that records application history |
| `resume_master.json` | Source of truth for resume content |
