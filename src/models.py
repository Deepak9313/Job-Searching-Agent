from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional


@dataclass
class SearchCriteria:
    """User search parameters and extracted resume context."""

    keywords: list[str]
    location: str = "India"
    experience_years: float = 0.0
    resume_skills: list[str] = field(default_factory=list)
    resume_path: Optional[str] = None
    max_companies: int = 5000
    min_score: float = 20.0
    include_naukri: bool = True
    include_linkedin: bool = True
    include_career_pages: bool = True
    include_aggregators: bool = True


@dataclass
class CompanyEntry:
    """Represents a company career page / ATS target in the registry."""

    name: str
    career_url: str
    ats_type: str = "auto"  # greenhouse, lever, ashby, smartrecruiters, workday, generic, auto
    ats_token: str = ""
    hq_india_city: str = ""
    industry: str = ""
    enabled: bool = True


@dataclass
class JobListing:
    """Normalized job posting model across all sources."""

    title: str
    company: str
    apply_link: str
    source: str
    location: str = "India"
    designation: str = ""
    description: str = ""
    experience_text: str = ""
    min_exp: Optional[float] = None
    max_exp: Optional[float] = None
    posted_at: Optional[datetime] = None
    posted_raw: str = ""
    salary: str = ""
    skills_found: list[str] = field(default_factory=list)
    matched_skills: list[str] = field(default_factory=list)
    relevance_score: float = 0.0
    is_remote_india: bool = False
<<<<<<< HEAD
=======
    hr_contact: str = ""
>>>>>>> main

    def posted_sort_key(self) -> datetime:
        """Return timezone-aware UTC datetime for fresh-to-old sorting."""
        if self.posted_at is None:
            return datetime(1970, 1, 1, tzinfo=timezone.utc)
        if self.posted_at.tzinfo is None:
            return self.posted_at.replace(tzinfo=timezone.utc)
        return self.posted_at.astimezone(timezone.utc)


@dataclass
class SourceStatus:
    """Tracks crawl outcome for a source or batch."""

    source: str
    fetched_count: int = 0
    matched_count: int = 0
    status: str = "ok"  # ok, partial, blocked, error
    message: str = ""
