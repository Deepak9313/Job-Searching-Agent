from __future__ import annotations

import asyncio
import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Optional

from src.company_discovery import discover_companies_from_jobs, run_discovery_batch
from src.company_registry import DEFAULT_COMPANIES_CSV
from src.crawlers.aggregators import crawl_aggregators
from src.crawlers.ats_crawlers import crawl_company_career_pages
from src.crawlers.base import MAX_JOB_AGE_DAYS, is_job_within_max_age
from src.crawlers.linkedin_crawler import crawl_linkedin
from src.crawlers.naukri_crawler import crawl_naukri
from src.database import DEFAULT_DB_PATH, JobDatabase
from src.email_notifier import send_excel_report
from src.excel_exporter import export_jobs_to_excel
from src.filter_and_rank import partition_and_rank_jobs
from src.hr_database import HRDatabase
from src.models import JobListing, SearchCriteria, SourceStatus
from src.resume_parser import parse_resume

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_PROFILE_PATH = BASE_DIR / "config" / "profile.json"
DEFAULT_OUTPUT_DIR = BASE_DIR / "output"


def load_env_file(env_path: str | Path | None = None) -> None:
    """Load simple KEY=VALUE lines from .env if present without overriding existing env."""
    path = Path(env_path) if env_path else (BASE_DIR / ".env")
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, val = stripped.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip())


def load_profile(profile_path: str | Path | None = None) -> dict:
    path = Path(profile_path) if profile_path else DEFAULT_PROFILE_PATH
    if not path.exists():
        return {
            "keywords": ["Python", "Backend Engineer"],
            "location": "Bengaluru, India",
            "experience_years": 2.0,
            "resume_path": "",
            "resume_skills": [],
            "max_companies": 5000,
            "min_score": 20.0,
            "include_naukri": True,
            "include_linkedin": True,
            "include_career_pages": True,
            "include_aggregators": True,
            "email_enabled": False,
            "email_to": "",
        }
    return json.loads(path.read_text(encoding="utf-8"))


def save_profile(profile_data: dict, profile_path: str | Path | None = None) -> Path:
    path = Path(profile_path) if profile_path else DEFAULT_PROFILE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(profile_data, indent=2), encoding="utf-8")
    return path


def _serialize_result(
    excel_path: Path,
    output_dir: str | Path,
    raw_count: int,
    ranked_jobs: list[JobListing],
    unmatched_jobs: list[tuple[JobListing, str]],
    criteria: SearchCriteria,
    statuses: list[SourceStatus],
    email_status: tuple[bool, str],
    latest_filename: str = "latest_india_jobs.xlsx",
) -> dict:
    return {
        "excel_path": str(excel_path),
        "latest_path": str(Path(output_dir) / latest_filename),
        "total_raw": raw_count,
        "matched_count": len(ranked_jobs),
        "unmatched_count": len(unmatched_jobs),
        "resume_skills": criteria.resume_skills,
        "statuses": [asdict(s) for s in statuses],
        "email_sent": email_status[0],
        "email_message": email_status[1],
        "top_jobs": [
            {
                "title": j.title,
                "designation": j.designation or j.title,
                "company": j.company,
                "location": j.location,
                "experience": j.experience_text,
                "apply_link": j.apply_link,
                "source": j.source,
                "relevance_score": j.relevance_score,
                "matched_skills": j.matched_skills,
                "description": (j.description or "")[:240],
                "posted_raw": j.posted_raw,
                "hr_contact": j.hr_contact,
            }
            for j in ranked_jobs[:100]
        ],
        "unmatched_jobs": [
            {
                "title": j.title,
                "designation": j.designation or j.title,
                "company": j.company,
                "location": j.location,
                "experience": j.experience_text,
                "apply_link": j.apply_link,
                "source": j.source,
                "relevance_score": j.relevance_score,
                "filter_reason": reason,
                "description": (j.description or "")[:240],
                "posted_raw": j.posted_raw,
                "hr_contact": j.hr_contact,
            }
            for j, reason in unmatched_jobs[:250]
        ],
    }


def export_from_sqlite(
    criteria: SearchCriteria,
    db: JobDatabase | None = None,
    output_dir: str | Path = DEFAULT_OUTPUT_DIR,
    send_email: bool = False,
    email_to: str | None = None,
) -> dict:
    """Filter continuously-crawled jobs already stored in SQLite and export to Excel instantly."""
    load_env_file()
    database = db or JobDatabase(DEFAULT_DB_PATH)
    database.seed_from_csv(DEFAULT_COMPANIES_CSV)

    if criteria.resume_path and Path(criteria.resume_path).exists() and not criteria.resume_skills:
        parsed = parse_resume(criteria.resume_path, extra_skills=criteria.keywords)
        criteria.resume_skills = parsed["skills"]

    db_jobs = database.query_jobs(max_age_days=MAX_JOB_AGE_DAYS, limit=10000)
    stats = database.get_stats()
    ranked_jobs, unmatched_jobs = partition_and_rank_jobs(db_jobs, criteria)
    database.upsert_categorized_jobs(ranked_jobs, unmatched_jobs)

    statuses = [
        SourceStatus(
            source="SQLite Background Index",
            fetched_count=len(db_jobs),
            matched_count=len(ranked_jobs),
            status="ok",
            message=(
                f"{stats['total_companies']} companies stored "
                f"({stats['crawled_companies']} crawled, {stats['discovered_companies']} auto-discovered)."
            ),
        )
    ]

    excel_path = export_jobs_to_excel(
        jobs=ranked_jobs,
        criteria=criteria,
        source_statuses=statuses,
        output_dir=output_dir,
        total_raw_fetched=len(db_jobs),
        unmatched_jobs=unmatched_jobs,
    )

    email_status = (False, "Email sharing skipped.")
    if send_email:
        email_status = send_excel_report(
            excel_path=excel_path,
            keywords=criteria.keywords,
            location=criteria.location,
            job_count=len(ranked_jobs),
            email_to=email_to,
        )

    return _serialize_result(
        excel_path, output_dir, len(db_jobs), ranked_jobs, unmatched_jobs, criteria, statuses, email_status
    )


async def run_job_search(
    criteria: SearchCriteria,
    companies_csv: str | Path | None = None,
    output_dir: str | Path = DEFAULT_OUTPUT_DIR,
    send_email: bool = False,
    email_to: str | None = None,
    progress_cb: Optional[Callable[[str], None]] = None,
    event_cb: Optional[Callable[[dict], None]] = None,
    db: JobDatabase | None = None,
    hr_db: HRDatabase | None = None,
    run_company_discovery: bool = False,
) -> dict:
    """Execute multi-source India job crawl, persist companies/jobs in SQLite, and export Excel."""
    load_env_file()
    database = db or JobDatabase(DEFAULT_DB_PATH)
    hr_database = hr_db or HRDatabase(database.db_path.parent / "hr_contacts.db")
    database.seed_from_csv(companies_csv or DEFAULT_COMPANIES_CSV)

    if run_company_discovery:
        try:
            added, disc_msg = await run_discovery_batch(database, batch_size=35)
            if progress_cb:
                progress_cb(disc_msg)
        except Exception:
            pass

    def notify(
        msg: str,
        phase: str = "Crawling",
        percent: int | None = None,
        source_counts: dict | None = None,
        companies_done: int | None = None,
        companies_total: int | None = None,
        jobs_found: int | None = None,
    ) -> None:
        if progress_cb:
            progress_cb(msg)
        if event_cb:
            payload: dict = {"message": msg, "phase": phase}
            if percent is not None:
                payload["percent"] = percent
            if source_counts is not None:
                payload["source_counts"] = source_counts
            if companies_done is not None:
                payload["companies_done"] = companies_done
            if companies_total is not None:
                payload["companies_total"] = companies_total
            if jobs_found is not None:
                payload["jobs_found"] = jobs_found
            event_cb(payload)

    if criteria.resume_path and Path(criteria.resume_path).exists() and not criteria.resume_skills:
        notify("Extracting key skills from uploaded resume...", phase="Resume Skills", percent=5)
        parsed = parse_resume(criteria.resume_path, extra_skills=criteria.keywords)
        criteria.resume_skills = parsed["skills"]

    source_counts: dict[str, int] = {}
    notify("Initializing multi-source India job crawl...", phase="Initializing", percent=8, source_counts=source_counts)

    async def _run_source(name: str, coro):
        notify(f"Scanning {name} for India openings...", phase=name, source_counts=dict(source_counts))
        jobs_part, status_part = await coro
        source_counts[name] = status_part.fetched_count
        notify(
            f"{name}: {status_part.fetched_count} postings ({status_part.status})",
            phase=name,
            source_counts=dict(source_counts),
        )
        return jobs_part, status_part

    tasks = []
    if criteria.include_naukri:
        tasks.append(_run_source("Naukri.com", crawl_naukri(criteria.keywords, criteria.location, criteria.experience_years)))
    if criteria.include_linkedin:
        tasks.append(_run_source("LinkedIn India", crawl_linkedin(criteria.keywords, criteria.location, criteria.experience_years)))
    if criteria.include_aggregators:
        tasks.append(_run_source("Aggregators", crawl_aggregators(criteria.keywords, criteria.location)))

    if criteria.include_career_pages:
        companies = database.get_all_companies(limit=criteria.max_companies)
        max_conc = int(os.getenv("MAX_CONCURRENCY", "40") or 40)
        timeout_sec = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "15") or 15)

        def _career_progress(done: int, total: int, found: int, company_name: str = "") -> None:
            pct = 12 + int((done / max(total, 1)) * 63)  # 12% -> 75%
            source_counts["Career Pages"] = found
            tail = f" ({company_name})" if company_name else ""
            notify(
                f"Crawled {done}/{total} career pages{tail} — {found} India jobs found",
                phase="Career Pages",
                percent=pct,
                source_counts=dict(source_counts),
                companies_done=done,
                companies_total=total,
                jobs_found=found,
            )

        notify(f"Starting career-page crawl across {len(companies)} companies...", phase="Career Pages", percent=12)
        tasks.append(
            crawl_company_career_pages(
                companies=companies,
                keywords=criteria.keywords,
                max_concurrency=max_conc,
                timeout_seconds=timeout_sec,
                progress_cb=_career_progress,
            )
        )

    results = await asyncio.gather(*tasks, return_exceptions=True)

    live_jobs: list[JobListing] = []
    statuses: list[SourceStatus] = []
    for res in results:
        if isinstance(res, Exception):
            statuses.append(SourceStatus(source="Crawler Task", status="error", message=str(res)))
        elif isinstance(res, tuple):
            jobs_part, status_part = res
            live_jobs.extend(jobs_part)
            statuses.append(status_part)

    # Drop stale postings (> 1.5 months / 45 days) before saving or combining
    live_jobs = [j for j in live_jobs if is_job_within_max_age(j.posted_at, max_age_days=MAX_JOB_AGE_DAYS)]

    # Persist newly crawled jobs & auto-discover new companies into SQLite
    if live_jobs:
        notify(
            f"Saving {len(live_jobs)} crawled jobs & discovering new companies in SQLite...",
            phase="SQLite & Discovery",
            percent=80,
            source_counts=dict(source_counts),
        )
        database.upsert_jobs(live_jobs)
        hr_candidates = [
            j
            for j in live_jobs
            if j.hr_contact or "naukri" in (j.source or "").lower() or "hirist" in (j.source or "").lower()
        ]
        if hr_candidates:
            hr_database.upsert_hr_from_jobs(hr_candidates, search_keywords=criteria.keywords)
        try:
            added_comps = await discover_companies_from_jobs(database, live_jobs, max_probe=20)
            if added_comps:
                statuses.append(
                    SourceStatus(
                        source="Auto Company Discovery",
                        fetched_count=added_comps,
                        status="ok",
                        message=f"Added {added_comps} newly discovered company career pages to SQLite.",
                    )
                )
                notify(
                    f"Discovered {added_comps} new company career pages into SQLite",
                    phase="SQLite & Discovery",
                    percent=85,
                )
        except Exception:
            pass

    # Combine with continuously crawled background jobs from SQLite
    db_jobs = database.query_jobs(max_age_days=MAX_JOB_AGE_DAYS, limit=10000)
    source_counts["SQLite Index"] = len(db_jobs)
    combined_raw = live_jobs + db_jobs
    statuses.append(
        SourceStatus(
            source="SQLite Background Index",
            fetched_count=len(db_jobs),
            status="ok",
            message=f"{database.get_stats()['total_companies']} companies stored in SQLite.",
        )
    )

    notify(
        f"Filtering & sorting {len(combined_raw)} postings (India-only, freshest first)...",
        phase="Filtering & Ranking",
        percent=90,
        source_counts=dict(source_counts),
    )
    ranked_jobs, unmatched_jobs = partition_and_rank_jobs(combined_raw, criteria)
    database.upsert_categorized_jobs(ranked_jobs, unmatched_jobs)

    notify(
        f"Generating Excel ({len(ranked_jobs)} matched + {len(unmatched_jobs)} unfiltered in separate sheet)...",
        phase="Excel Export",
        percent=95,
        source_counts=dict(source_counts),
        jobs_found=len(ranked_jobs),
    )
    excel_path = export_jobs_to_excel(
        jobs=ranked_jobs,
        criteria=criteria,
        source_statuses=statuses,
        output_dir=output_dir,
        total_raw_fetched=len(combined_raw),
        unmatched_jobs=unmatched_jobs,
    )

    email_status = (False, "Email sharing skipped.")
    if send_email:
        notify("Sending Excel report via email...", phase="Email Sharing", percent=98)
        email_status = send_excel_report(
            excel_path=excel_path,
            keywords=criteria.keywords,
            location=criteria.location,
            job_count=len(ranked_jobs),
            email_to=email_to,
        )

    notify(
        f"Done! {len(ranked_jobs)} matched + {len(unmatched_jobs)} unfiltered India jobs exported.",
        phase="Completed",
        percent=100,
        source_counts=dict(source_counts),
        jobs_found=len(ranked_jobs),
    )
    return _serialize_result(
        excel_path, output_dir, len(combined_raw), ranked_jobs, unmatched_jobs, criteria, statuses, email_status
    )
