from datetime import datetime, timezone
from pathlib import Path
import asyncio

from src.agent import export_from_sqlite
from src.background_worker import BackgroundCrawlerDaemon
from src.database import JobDatabase
from src.models import CompanyEntry, JobListing, SearchCriteria


def test_sqlite_company_and_job_persistence(tmp_path: Path):
    db = JobDatabase(tmp_path / "jobs.db")
    added = db.upsert_companies(
        [
            CompanyEntry(name="Razorpay", career_url="https://boards.greenhouse.io/razorpay", hq_india_city="Bengaluru"),
            CompanyEntry(name="CRED", career_url="https://jobs.lever.co/cred", hq_india_city="Bengaluru"),
            CompanyEntry(name="Razorpay", career_url="https://boards.greenhouse.io/razorpay"),  # duplicate ignored
        ],
        source_discovered="ats_discovery",
    )
    assert added == 2
    assert db.company_exists("Razorpay")

    batch = db.get_companies_for_crawl(limit=10)
    assert len(batch) == 2
    comp_id, _ = batch[0]
    db.mark_company_crawled(comp_id, jobs_found=5, status="active")

    stored = db.upsert_jobs(
        [
            JobListing(
                title="Python Backend Engineer",
                company="Razorpay",
                apply_link="https://boards.greenhouse.io/razorpay/jobs/1",
                source="Career Page (Greenhouse)",
                location="Bengaluru, India",
                description="Python, FastAPI, PostgreSQL 3-5 years experience",
                posted_at=datetime.now(timezone.utc),
                posted_raw="Today",
            )
        ]
    )
    assert stored == 1
    queried = db.query_jobs()
    assert len(queried) == 1
    assert queried[0].company == "Razorpay"

    # Verify instant Excel export from SQLite
    out_dir = tmp_path / "output"
    res = export_from_sqlite(
        criteria=SearchCriteria(
            keywords=["Python", "Backend"],
            location="Bengaluru",
            experience_years=4.0,
            resume_skills=["Python", "FastAPI"],
        ),
        db=db,
        output_dir=out_dir,
    )
    assert res["matched_count"] == 1
    assert Path(res["excel_path"]).exists()


def test_daemon_start_pause_resume_stop(tmp_path: Path):
    async def _run():
        db = JobDatabase(tmp_path / "daemon.db")
        daemon = BackgroundCrawlerDaemon(db=db, batch_size=5, max_concurrency=5)
        daemon.state = "running"
        assert daemon.pause() is True
        assert daemon.state == "paused"
        assert db.get_state("daemon_paused") == "true"

        assert daemon.resume() is True
        assert daemon.state == "running"
        assert db.get_state("daemon_paused") == "false"
        await daemon.stop()
        assert daemon.state == "stopped"

    asyncio.run(_run())
