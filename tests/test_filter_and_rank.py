from datetime import datetime, timedelta, timezone

from src.filter_and_rank import partition_and_rank_jobs, score_and_filter_jobs
from src.models import JobListing, SearchCriteria


def test_filter_india_only_and_sort_fresh_to_old():
    now = datetime.now(timezone.utc)
    criteria = SearchCriteria(
        keywords=["Python", "Backend"],
        location="Bengaluru",
        experience_years=3.0,
        resume_skills=["Python", "FastAPI", "PostgreSQL", "Docker"],
        min_score=20.0,
    )

    jobs = [
        JobListing(
            title="Senior Python Backend Engineer",
            company="AlphaTech",
            apply_link="https://example.com/old",
            source="Naukri.com",
            location="Bengaluru, India",
            description="2-5 years experience with Python, FastAPI, PostgreSQL",
            posted_at=now - timedelta(days=5),
            posted_raw="5 days ago",
        ),
        JobListing(
            title="Python Backend Developer",
            company="BetaCorp",
            apply_link="https://example.com/fresh",
            source="Career Page (Greenhouse)",
            location="Bengaluru, Karnataka, India",
            description="Looking for 2-4 years experience in Python, FastAPI, Docker.",
            posted_at=now - timedelta(hours=2),
            posted_raw="2 hours ago",
        ),
        JobListing(
            title="Python Backend Engineer",
            company="USCorp",
            apply_link="https://example.com/us",
            source="Career Page (Lever)",
            location="New York, USA",
            description="Python FastAPI role in NYC",
            posted_at=now,
            posted_raw="Just now",
        ),
        # Duplicate of BetaCorp from LinkedIn (should prefer direct Career Page)
        JobListing(
            title="Python Backend Developer",
            company="BetaCorp",
            apply_link="https://linkedin.com/jobs/view/123",
            source="LinkedIn",
            location="Bengaluru",
            description="Python FastAPI",
            posted_at=now - timedelta(hours=2),
            posted_raw="2 hours ago",
        ),
    ]

    ranked, unmatched = partition_and_rank_jobs(jobs, criteria)
    assert len(ranked) == 2
    assert ranked[0].company == "BetaCorp"
    assert ranked[0].apply_link == "https://example.com/fresh"
    assert ranked[1].company == "AlphaTech"
    assert "Python" in ranked[0].matched_skills
    assert "FastAPI" in ranked[0].matched_skills
    assert len(unmatched) == 1
    assert unmatched[0][0].company == "USCorp"
    assert "Non-India" in unmatched[0][1]
<<<<<<< HEAD
=======


def test_filter_excludes_jobs_older_than_45_days():
    now = datetime.now(timezone.utc)
    criteria = SearchCriteria(keywords=["Python"], location="Bengaluru", experience_years=3.0)
    jobs = [
        JobListing(
            title="Python Engineer",
            company="FreshTech",
            apply_link="https://example.com/fresh",
            source="Career Page (Greenhouse)",
            location="Bengaluru, India",
            description="Python role",
            posted_at=now - timedelta(days=10),
        ),
        JobListing(
            title="Python Engineer",
            company="OldTech",
            apply_link="https://example.com/old",
            source="Career Page (Greenhouse)",
            location="Bengaluru, India",
            description="Python role",
            posted_at=now - timedelta(days=47),
        ),
    ]
    matched, unmatched = partition_and_rank_jobs(jobs, criteria)
    assert len(matched) == 1
    assert matched[0].company == "FreshTech"
    assert len(unmatched) == 0
>>>>>>> main
