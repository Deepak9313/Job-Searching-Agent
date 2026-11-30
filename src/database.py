from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
import threading
from typing import Iterable, Optional
from urllib.parse import urlparse

from src.company_registry import DEFAULT_COMPANIES_CSV, detect_ats_from_url, load_companies
from src.crawlers.base import MAX_JOB_AGE_DAYS, is_job_within_max_age
from src.models import CompanyEntry, JobListing

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "jobs_hunter.db"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_company_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def normalize_job_dedup_key(company: str, title: str) -> str:
    c = re.sub(r"[^a-z0-9]+", " ", (company or "").lower()).strip()
    t = re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()
    return f"{c}::{t}"


def _source_priority(source: str) -> int:
    s = (source or "").lower()
    if "career page" in s:
        return 3
    if "naukri" in s or "linkedin" in s:
        return 2
    return 1


class JobDatabase:
    """Thread-safe SQLite store for India companies, career URLs, jobs, and daemon state."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS companies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    norm_name TEXT NOT NULL UNIQUE,
                    career_url TEXT NOT NULL,
                    domain TEXT DEFAULT '',
                    ats_type TEXT DEFAULT 'auto',
                    ats_token TEXT DEFAULT '',
                    hq_india_city TEXT DEFAULT '',
                    industry TEXT DEFAULT '',
                    source_discovered TEXT DEFAULT 'seed',
                    status TEXT DEFAULT 'pending',
                    jobs_found_count INTEGER DEFAULT 0,
                    last_crawled_at TEXT,
                    created_at TEXT NOT NULL,
                    enabled INTEGER DEFAULT 1
                );

                CREATE INDEX IF NOT EXISTS idx_companies_crawl
                ON companies(enabled, last_crawled_at);

                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dedup_key TEXT NOT NULL UNIQUE,
                    title TEXT NOT NULL,
                    designation TEXT DEFAULT '',
                    company_name TEXT NOT NULL,
                    apply_link TEXT NOT NULL,
                    source TEXT NOT NULL,
                    location TEXT DEFAULT 'India',
                    description TEXT DEFAULT '',
                    experience_text TEXT DEFAULT '',
                    min_exp REAL,
                    max_exp REAL,
                    posted_at TEXT,
                    posted_raw TEXT DEFAULT '',
                    salary TEXT DEFAULT '',
                    skills_json TEXT DEFAULT '[]',
                    hr_contact TEXT DEFAULT '',
                    match_status TEXT DEFAULT 'unclassified',
                    filter_reason TEXT DEFAULT '',
                    relevance_score REAL DEFAULT 0.0,
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_jobs_posted
                ON jobs(posted_at DESC, last_seen_at DESC);

                CREATE TABLE IF NOT EXISTS daemon_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
            if "hr_contact" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN hr_contact TEXT DEFAULT ''")
            if "match_status" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN match_status TEXT DEFAULT 'unclassified'")
            if "filter_reason" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN filter_reason TEXT DEFAULT ''")
            if "relevance_score" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN relevance_score REAL DEFAULT 0.0")
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_jobs_match_status
                ON jobs(match_status, posted_at DESC, last_seen_at DESC);
                """
            )
        self.prune_old_jobs(max_age_days=MAX_JOB_AGE_DAYS)

    def prune_old_jobs(self, max_age_days: int = MAX_JOB_AGE_DAYS) -> int:
        """Delete any stored job postings older than max_age_days (default 45 days / 1.5 months)."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).isoformat()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                DELETE FROM jobs
                WHERE (posted_at IS NOT NULL AND posted_at < ?)
                   OR last_seen_at < ?
                """,
                (cutoff, cutoff),
            )
            return int(cur.rowcount or 0)

    def seed_from_csv(self, csv_path: str | Path | None = None) -> int:
        """Seed initial company list from CSV without overwriting discovered entries."""
        companies = load_companies(csv_path or DEFAULT_COMPANIES_CSV, limit=50000)
        return self.upsert_companies(companies, source_discovered="seed")

    def upsert_companies(
        self,
        entries: Iterable[CompanyEntry],
        source_discovered: str = "discovery",
    ) -> int:
        """Insert newly discovered companies; returns count of newly added rows."""
        now_iso = _utc_now_iso()
        added = 0
        with self._lock, self._connect() as conn:
            for entry in entries:
                norm = normalize_company_key(entry.name)
                if not norm or not entry.career_url:
                    continue
                ats_type = entry.ats_type or "auto"
                ats_token = entry.ats_token or ""
                if ats_type in {"", "auto"}:
                    ats_type, detected_token = detect_ats_from_url(entry.career_url)
                    if not ats_token:
                        ats_token = detected_token
                domain = urlparse(entry.career_url).netloc.lower()
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO companies (
                        name, norm_name, career_url, domain, ats_type, ats_token,
                        hq_india_city, industry, source_discovered, status,
                        jobs_found_count, created_at, enabled
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?)
                    """,
                    (
                        entry.name.strip(),
                        norm,
                        entry.career_url.strip(),
                        domain,
                        ats_type,
                        ats_token,
                        entry.hq_india_city.strip(),
                        entry.industry.strip(),
                        source_discovered,
                        now_iso,
                        1 if entry.enabled else 0,
                    ),
                )
                if cur.rowcount > 0:
                    added += 1
        return added

    def company_exists(self, name: str) -> bool:
        norm = normalize_company_key(name)
        if not norm:
            return False
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT 1 FROM companies WHERE norm_name = ?", (norm,)).fetchone()
            return row is not None

    def get_companies_for_crawl(self, limit: int = 40, stale_hours: int = 6) -> list[tuple[int, CompanyEntry]]:
        """Return uncrawled companies first, then companies not crawled within `stale_hours`."""
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=stale_hours)).isoformat()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, name, career_url, ats_type, ats_token, hq_india_city, industry, enabled
                FROM companies
                WHERE enabled = 1
                  AND (last_crawled_at IS NULL OR last_crawled_at < ?)
                ORDER BY (last_crawled_at IS NOT NULL), last_crawled_at ASC, id ASC
                LIMIT ?
                """,
                (cutoff, limit),
            ).fetchall()

            # If everything was crawled recently, cycle from oldest crawled anyway
            if not rows:
                rows = conn.execute(
                    """
                    SELECT id, name, career_url, ats_type, ats_token, hq_india_city, industry, enabled
                    FROM companies
                    WHERE enabled = 1
                    ORDER BY last_crawled_at ASC, id ASC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()

        return [
            (
                int(r["id"]),
                CompanyEntry(
                    name=r["name"],
                    career_url=r["career_url"],
                    ats_type=r["ats_type"] or "auto",
                    ats_token=r["ats_token"] or "",
                    hq_india_city=r["hq_india_city"] or "",
                    industry=r["industry"] or "",
                    enabled=bool(r["enabled"]),
                ),
            )
            for r in rows
        ]

    def get_all_companies(self, limit: int = 5000) -> list[CompanyEntry]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT name, career_url, ats_type, ats_token, hq_india_city, industry, enabled
                FROM companies
                WHERE enabled = 1
                ORDER BY id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            CompanyEntry(
                name=r["name"],
                career_url=r["career_url"],
                ats_type=r["ats_type"] or "auto",
                ats_token=r["ats_token"] or "",
                hq_india_city=r["hq_india_city"] or "",
                industry=r["industry"] or "",
                enabled=bool(r["enabled"]),
            )
            for r in rows
        ]

    def mark_company_crawled(self, company_id: int, jobs_found: int, status: str = "active") -> None:
        now_iso = _utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE companies
                SET last_crawled_at = ?, jobs_found_count = ?, status = ?
                WHERE id = ?
                """,
                (now_iso, jobs_found, status, company_id),
            )

    def _upsert_job_row(
        self,
        conn: sqlite3.Connection,
        job: JobListing,
        now_dt: datetime,
        now_iso: str,
        match_status: str = "",
        filter_reason: str = "",
        max_age_days: int = MAX_JOB_AGE_DAYS,
    ) -> int:
        dedup_key = normalize_job_dedup_key(job.company, job.title)
        if not dedup_key or not job.title or not job.apply_link:
            return 0
        if not is_job_within_max_age(job.posted_at, max_age_days=max_age_days, now=now_dt):
            return 0
        posted_iso = job.posted_at.astimezone(timezone.utc).isoformat() if job.posted_at else None
        skills_json = json.dumps(job.skills_found or [])
        status_val = match_status or "unclassified"
        reason_val = filter_reason or ""

        existing = conn.execute(
            "SELECT source, posted_at, description, hr_contact, match_status, filter_reason, relevance_score FROM jobs WHERE dedup_key = ?",
            (dedup_key,),
        ).fetchone()

        if existing is None:
            conn.execute(
                """
                INSERT INTO jobs (
                    dedup_key, title, designation, company_name, apply_link, source,
                    location, description, experience_text, min_exp, max_exp,
                    posted_at, posted_raw, salary, skills_json, hr_contact,
                    match_status, filter_reason, relevance_score, first_seen_at, last_seen_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dedup_key,
                    job.title,
                    job.designation or job.title,
                    job.company,
                    job.apply_link,
                    job.source,
                    job.location or "India",
                    job.description or "",
                    job.experience_text or "",
                    job.min_exp,
                    job.max_exp,
                    posted_iso,
                    job.posted_raw or "",
                    job.salary or "",
                    skills_json,
                    job.hr_contact or "",
                    status_val,
                    reason_val,
                    float(job.relevance_score or 0.0),
                    now_iso,
                    now_iso,
                ),
            )
            return 1

        old_prio = (_source_priority(existing["source"]), existing["posted_at"] or "", len(existing["description"] or ""))
        new_prio = (_source_priority(job.source), posted_iso or "", len(job.description or ""))
        effective_status = match_status or existing["match_status"] or "unclassified"
        effective_reason = (
            filter_reason
            if match_status == "unmatched"
            else ("" if match_status == "matched" else (existing["filter_reason"] or ""))
        )
        effective_score = float(job.relevance_score) if match_status else float(existing["relevance_score"] or job.relevance_score or 0.0)

        if new_prio >= old_prio:
            conn.execute(
                """
                UPDATE jobs
                SET apply_link = ?, source = ?, location = ?, description = ?,
                    experience_text = COALESCE(NULLIF(?, ''), experience_text),
                    min_exp = COALESCE(?, min_exp),
                    max_exp = COALESCE(?, max_exp),
                    posted_at = COALESCE(?, posted_at),
                    posted_raw = COALESCE(NULLIF(?, ''), posted_raw),
                    skills_json = ?,
                    hr_contact = COALESCE(NULLIF(?, ''), hr_contact),
                    match_status = ?,
                    filter_reason = ?,
                    relevance_score = ?,
                    last_seen_at = ?
                WHERE dedup_key = ?
                """,
                (
                    job.apply_link,
                    job.source,
                    job.location or "India",
                    job.description or existing["description"],
                    job.experience_text or "",
                    job.min_exp,
                    job.max_exp,
                    posted_iso,
                    job.posted_raw or "",
                    skills_json,
                    job.hr_contact or "",
                    effective_status,
                    effective_reason,
                    effective_score,
                    now_iso,
                    dedup_key,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE jobs
                SET hr_contact = COALESCE(NULLIF(?, ''), hr_contact),
                    match_status = ?,
                    filter_reason = ?,
                    relevance_score = ?,
                    last_seen_at = ?
                WHERE dedup_key = ?
                """,
                (job.hr_contact or "", effective_status, effective_reason, effective_score, now_iso, dedup_key),
            )
        return 0

    def upsert_jobs(
        self,
        jobs: Iterable[JobListing],
        max_age_days: int = MAX_JOB_AGE_DAYS,
        match_status: str = "",
        filter_reason: str = "",
    ) -> int:
        """Insert or update fresh jobs in SQLite, skipping openings older than max_age_days."""
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()
        stored = 0
        self.prune_old_jobs(max_age_days=max_age_days)
        with self._lock, self._connect() as conn:
            for job in jobs:
                stored += self._upsert_job_row(
                    conn,
                    job,
                    now_dt,
                    now_iso,
                    match_status=match_status,
                    filter_reason=filter_reason,
                    max_age_days=max_age_days,
                )
        return stored

    def upsert_categorized_jobs(
        self,
        matched: Iterable[JobListing],
        unmatched: Iterable[tuple[JobListing, str]],
        max_age_days: int = MAX_JOB_AGE_DAYS,
    ) -> tuple[int, int]:
        """Store all jobs (both fit and non-fit) in SQLite, explicitly tagging matched vs unmatched."""
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()
        added_matched = 0
        added_unmatched = 0
        self.prune_old_jobs(max_age_days=max_age_days)
        with self._lock, self._connect() as conn:
            for job in matched:
                added_matched += self._upsert_job_row(
                    conn, job, now_dt, now_iso, match_status="matched", filter_reason="", max_age_days=max_age_days
                )
            for job, reason in unmatched:
                added_unmatched += self._upsert_job_row(
                    conn,
                    job,
                    now_dt,
                    now_iso,
                    match_status="unmatched",
                    filter_reason=reason or "Unmatched",
                    max_age_days=max_age_days,
                )
        return added_matched, added_unmatched

    def query_jobs(self, max_age_days: int = MAX_JOB_AGE_DAYS, limit: int = 5000) -> list[JobListing]:
        """Load indexed India jobs from SQLite sorted freshest to oldest (excluding jobs > max_age_days old)."""
        self.prune_old_jobs(max_age_days=max_age_days)
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).isoformat()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT title, designation, company_name, apply_link, source, location,
                       description, experience_text, min_exp, max_exp,
                       posted_at, posted_raw, salary, skills_json, hr_contact, last_seen_at
                FROM jobs
                WHERE last_seen_at >= ?
                  AND (posted_at IS NULL OR posted_at >= ?)
                ORDER BY COALESCE(posted_at, last_seen_at) DESC
                LIMIT ?
                """,
                (cutoff, cutoff, limit),
            ).fetchall()

        results: list[JobListing] = []
        for r in rows:
            posted_dt: Optional[datetime] = None
            raw_iso = r["posted_at"] or r["last_seen_at"]
            if raw_iso:
                try:
                    posted_dt = datetime.fromisoformat(raw_iso)
                    if posted_dt.tzinfo is None:
                        posted_dt = posted_dt.replace(tzinfo=timezone.utc)
                except ValueError:
                    posted_dt = None
            try:
                skills = json.loads(r["skills_json"] or "[]")
            except json.JSONDecodeError:
                skills = []
            results.append(
                JobListing(
                    title=r["title"],
                    designation=r["designation"] or r["title"],
                    company=r["company_name"],
                    apply_link=r["apply_link"],
                    source=r["source"],
                    location=r["location"] or "India",
                    description=r["description"] or "",
                    experience_text=r["experience_text"] or "",
                    min_exp=r["min_exp"],
                    max_exp=r["max_exp"],
                    posted_at=posted_dt,
                    posted_raw=r["posted_raw"] or "",
                    salary=r["salary"] or "",
                    skills_found=skills,
                    hr_contact=r["hr_contact"] or "",
                )
            )
        return results

    def query_jobs_by_category(
        self,
        match_status: str | None = None,
        source_filter: str = "",
        search: str = "",
        max_age_days: int = MAX_JOB_AGE_DAYS,
        limit: int = 500,
    ) -> list[dict]:
        """Query stored jobs filtered by match category ('matched', 'unmatched', 'unclassified') and/or source."""
        self.prune_old_jobs(max_age_days=max_age_days)
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).isoformat()
        clauses = ["last_seen_at >= ?", "(posted_at IS NULL OR posted_at >= ?)"]
        params: list[object] = [cutoff, cutoff]

        if match_status and match_status.strip().lower() in {"matched", "unmatched", "unclassified"}:
            clauses.append("match_status = ?")
            params.append(match_status.strip().lower())
        if source_filter.strip():
            clauses.append("LOWER(source) LIKE ?")
            params.append(f"%{source_filter.strip().lower()}%")
        if search.strip():
            like = f"%{search.strip()}%"
            clauses.append("(title LIKE ? OR company_name LIKE ? OR location LIKE ? OR description LIKE ? OR filter_reason LIKE ?)")
            params.extend([like, like, like, like, like])

        params.append(limit)
        sql = f"""
            SELECT id, title, designation, company_name, apply_link, source, location,
                   description, experience_text, min_exp, max_exp,
                   posted_at, posted_raw, salary, skills_json, hr_contact,
                   match_status, filter_reason, relevance_score, first_seen_at, last_seen_at
            FROM jobs
            WHERE {' AND '.join(clauses)}
            ORDER BY COALESCE(posted_at, last_seen_at) DESC, relevance_score DESC
            LIMIT ?
        """
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()

        out: list[dict] = []
        for r in rows:
            try:
                skills = json.loads(r["skills_json"] or "[]")
            except json.JSONDecodeError:
                skills = []
            item = dict(r)
            item["skills_found"] = skills
            item["company"] = item.pop("company_name")
            out.append(item)
        return out

    def list_companies_preview(self, limit: int = 50, search: str = "") -> list[dict]:
        with self._lock, self._connect() as conn:
            if search.strip():
                like = f"%{search.strip()}%"
                rows = conn.execute(
                    """
                    SELECT id, name, career_url, ats_type, hq_india_city, source_discovered, status, jobs_found_count, last_crawled_at
                    FROM companies
                    WHERE name LIKE ? OR career_url LIKE ? OR hq_india_city LIKE ?
                    ORDER BY jobs_found_count DESC, id DESC
                    LIMIT ?
                    """,
                    (like, like, like, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, name, career_url, ats_type, hq_india_city, source_discovered, status, jobs_found_count, last_crawled_at
                    FROM companies
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    def get_stats(self) -> dict:
        with self._lock, self._connect() as conn:
            total_companies = conn.execute("SELECT COUNT(*) FROM companies WHERE enabled = 1").fetchone()[0]
            crawled_companies = conn.execute(
                "SELECT COUNT(*) FROM companies WHERE enabled = 1 AND last_crawled_at IS NOT NULL"
            ).fetchone()[0]
            discovered_companies = conn.execute(
                "SELECT COUNT(*) FROM companies WHERE source_discovered != 'seed'"
            ).fetchone()[0]
            total_jobs = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
            matched_jobs = conn.execute("SELECT COUNT(*) FROM jobs WHERE match_status = 'matched'").fetchone()[0]
            unmatched_jobs = conn.execute("SELECT COUNT(*) FROM jobs WHERE match_status = 'unmatched'").fetchone()[0]
            active_company_boards = conn.execute(
                "SELECT COUNT(*) FROM companies WHERE jobs_found_count > 0"
            ).fetchone()[0]
        return {
            "total_companies": int(total_companies),
            "crawled_companies": int(crawled_companies),
            "discovered_companies": int(discovered_companies),
            "active_company_boards": int(active_company_boards),
            "total_jobs_indexed": int(total_jobs),
            "matched_jobs_count": int(matched_jobs),
            "unmatched_jobs_count": int(unmatched_jobs),
        }

    def get_state(self, key: str, default: str = "") -> str:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM daemon_state WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_state(self, key: str, value: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO daemon_state (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, str(value)),
            )
