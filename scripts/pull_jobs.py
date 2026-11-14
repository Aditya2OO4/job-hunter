"""
Pull jobs once, from the command line - no Celery or Redis needed.

    python -m scripts.pull_jobs                 # pull, score, save the best 15 new jobs
    python -m scripts.pull_jobs --dry-run       # same, but print only; nothing is written
    python -m scripts.pull_jobs --limit 10      # keep fewer
    python -m scripts.pull_jobs --tailor        # then tailor resumes (this is what uses Groq)
    python -m scripts.pull_jobs --rescan        # also re-score jobs already in the DB
    python -m scripts.pull_jobs --explain       # show why each job scored what it did

Needs the database (see README: docker compose up -d, then python bootstrap_db.py)
unless --dry-run is given.
"""
import argparse
import json
import logging
import sys
from datetime import datetime, timezone

from app.core.config import settings
from app.core.llm_budget import budget
from app.ingestion.orchestrator import run_pipeline
from app.matching.filters import age_in_days


def _clip(text: str, width: int) -> str:
    text = (text or "").replace("\n", " ")
    return text if len(text) <= width else text[: width - 1] + "…"


def print_jobs(jobs: list[dict]) -> None:
    selected = [j for j in jobs if j["passes"]]
    if not selected:
        print("\nNo new jobs passed the filters this run.")
        return
    print(f"\n{'#':>2}  {'score':>5}  {'age':>4}  {'title':<44} {'company':<22} {'where':<26} {'source':<14} matched skills")
    now = datetime.now(timezone.utc)
    for i, j in enumerate(selected, 1):
        age = age_in_days(j.get("posted_at"), now)
        where = "Remote" if j.get("remote") else j.get("location") or ""
        skills = ", ".join(j["match_breakdown"]["matched_skills"][:6])
        print(
            f"{i:>2}  {j['match_score']:>5.0%}  {('%dd' % age) if age is not None else '  ?':>4}  "
            f"{_clip(j['title'], 44):<44} {_clip(j['company'], 22):<22} {_clip(where, 26):<26} "
            f"{j['source'].value:<14} {skills}"
        )


def print_explanations(jobs: list[dict]) -> None:
    """Why each job scored what it did - the way to tune thresholds and spot false matches."""
    pct = lambda v: "n/a" if v is None else f"{v:.0%}"
    for j in jobs:
        b = j["match_breakdown"]
        verdict = "PASS" if j["passes"] else f"skipped: {j['skip_reason']}"
        print(f"\n{j['match_score']:.0%}  {j['title']} @ {j['company']}  [{verdict}]")
        print(f"    {j['apply_url']}")
        print(f"    skills {pct(b['skill_match_ratio'])} | experience {pct(b['experience_score'])}"
              f" (asks {b['experience_required_years']}) | education {pct(b['education_score'])}")
        print(f"    matched: {', '.join(b['matched_skills']) or '-'}")
        print(f"    missing: {', '.join(b['missing_skills'][:12]) or '-'}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Pull, filter, score and save new jobs.")
    parser.add_argument("--explain", action="store_true", help="show matched/missing skills and score components for every job")
    parser.add_argument("--limit", type=int, default=settings.max_jobs_per_run, help="max jobs to keep (default MAX_JOBS_PER_RUN)")
    parser.add_argument("--dry-run", action="store_true", help="print results, write nothing, no database needed")
    parser.add_argument("--tailor", action="store_true", help="after saving, generate tailored resumes (uses Groq)")
    parser.add_argument("--rescan", action="store_true", help="include jobs already saved in the database")
    parser.add_argument("--json", action="store_true", help="print the run summary as JSON only")
    args = parser.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    db = None
    is_known = None
    if not args.dry_run:
        import bootstrap_db
        from app.core.db import SessionLocal
        from app.ingestion.persistence import make_known_checker

        bootstrap_db.main()  # idempotent: creates tables / adds new columns and source names
        db = SessionLocal()
        if not args.rescan:
            is_known = make_known_checker(db)

    print(f"Pulling jobs (keeping at most {args.limit}, posted within {settings.max_job_age_days} days)...")
    listing: list = []
    jobs, stats = run_pipeline(is_known=is_known, limit=args.limit, listing=listing)

    summary = {"pipeline": stats}
    if db is not None:
        from app.ingestion.persistence import persist_pipeline_results, record_pull_run

        summary["saved"] = persist_pipeline_results(db, jobs)
        run = record_pull_run(db, stats, listing)
        summary["pull_page"] = (
            f"{len(listing)} jobs listed on the dashboard's Pulls tab (run {run.id[:8]}); "
            f"{stats['selected']} picked for tailoring"
        )

        if args.tailor:
            from celery_worker import _tailor_matched_jobs

            used_before = budget.used_today()["tokens"]
            summary["tailoring"] = _tailor_matched_jobs(args.limit)
            summary["groq_tokens_used_this_run"] = budget.used_today()["tokens"] - used_before
            summary["groq_tokens_left_today"] = budget.remaining_today()
        db.close()

    if args.json:
        print(json.dumps(summary, indent=2, default=str))
        return 0

    print_jobs(jobs)
    by_bucket = {b: sum(1 for e in listing if e["bucket"] == b) for b in ("selected", "over_cap", "below")}
    print(f"\nIn your field this run: {len(listing)} jobs "
          f"({by_bucket['selected']} picked for tailoring, {by_bucket['over_cap']} more that passed, "
          f"{by_bucket['below']} under the match threshold) - all of them are on the Pulls tab.")
    if args.explain:
        print_explanations(jobs)
    print("\nRun summary")
    for key, value in stats.items():
        print(f"  {key}: {value}")
    for key in ("saved", "pull_page", "tailoring", "groq_tokens_used_this_run", "groq_tokens_left_today"):
        if key in summary:
            print(f"  {key}: {summary[key]}")
    if args.dry_run:
        print("\n(dry run - nothing was saved)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
