from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3
import threading
from typing import Iterable

from src.hr_extractor import extract_hr_contacts, infer_hiring_profile
from src.models import JobListing

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_HR_DB_PATH = BASE_DIR / "data" / "hr_contacts.db"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _norm_company(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def _merge_profiles(existing: str, new_profile: str) -> str:
    items: list[str] = []
    seen: set[str] = set()
    for part in f"{existing},{new_profile}".split(","):
        clean = part.strip()
        low = clean.lower()
        if clean and low not in seen:
            seen.add(low)
            items.append(clean)
    return ", ".join(items) if items else "General Hiring"


class HRDatabase:
    """Separate SQLite store for HR emails/contacts with hiring-profile flags."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else DEFAULT_HR_DB_PATH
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
                CREATE TABLE IF NOT EXISTS hr_contacts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dedup_key TEXT NOT NULL UNIQUE,
                    hr_name TEXT DEFAULT '',
                    email TEXT DEFAULT '',
                    phone TEXT DEFAULT '',
                    contact_display TEXT DEFAULT '',
                    company_name TEXT NOT NULL,
                    hiring_profile TEXT NOT NULL,
                    job_title TEXT DEFAULT '',
                    location TEXT DEFAULT 'India',
                    apply_link TEXT DEFAULT '',
                    source TEXT DEFAULT 'Naukri.com',
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_hr_profile
                ON hr_contacts(hiring_profile, last_seen_at DESC);

                CREATE INDEX IF NOT EXISTS idx_hr_company
                ON hr_contacts(company_name, last_seen_at DESC);
                """
            )

    def upsert_hr_from_jobs(
        self,
        jobs: Iterable[JobListing],
        search_keywords: list[str] | None = None,
    ) -> int:
        """Extract HR contact info from jobs and store/merge into hr_contacts.db."""
        now_iso = _utc_now_iso()
        saved = 0
        with self._lock, self._connect() as conn:
            for job in jobs:
                info = extract_hr_contacts(f"{job.hr_contact}\n{job.description}")
                if not info["has_contact"]:
                    continue

                email = str(info["primary_email"])
                phone = str(info["primary_phone"])
                contact_display = str(info["contact_summary"])
                hr_name = str(info["hr_name"])
                if contact_display and not job.hr_contact:
                    job.hr_contact = contact_display

                profile_flag = infer_hiring_profile(
                    job.designation or job.title,
                    keywords=search_keywords,
                    description=job.description,
                )
                contact_key = email.lower() if email else re.sub(r"\D", "", phone)
                dedup_key = f"{_norm_company(job.company)}::{contact_key}"
                if not contact_key:
                    continue

                existing = conn.execute(
                    "SELECT id, hr_name, email, phone, hiring_profile FROM hr_contacts WHERE dedup_key = ?",
                    (dedup_key,),
                ).fetchone()

                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO hr_contacts (
                            dedup_key, hr_name, email, phone, contact_display,
                            company_name, hiring_profile, job_title, location,
                            apply_link, source, first_seen_at, last_seen_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            dedup_key,
                            hr_name,
                            email,
                            phone,
                            contact_display,
                            job.company,
                            profile_flag,
                            job.title,
                            job.location or "India",
                            job.apply_link,
                            job.source,
                            now_iso,
                            now_iso,
                        ),
                    )
                    saved += 1
                else:
                    merged_profiles = _merge_profiles(existing["hiring_profile"], profile_flag)
                    merged_email = existing["email"] or email
                    merged_phone = existing["phone"] or phone
                    merged_name = existing["hr_name"] or hr_name
                    parts = [p for p in (merged_email, merged_phone) if p]
                    merged_display = " | ".join(parts) or contact_display
                    conn.execute(
                        """
                        UPDATE hr_contacts
                        SET hr_name = ?, email = ?, phone = ?, contact_display = ?,
                            hiring_profile = ?, job_title = ?, location = ?,
                            apply_link = ?, source = ?, last_seen_at = ?
                        WHERE id = ?
                        """,
                        (
                            merged_name,
                            merged_email,
                            merged_phone,
                            merged_display,
                            merged_profiles,
                            job.title,
                            job.location or "India",
                            job.apply_link,
                            job.source,
                            now_iso,
                            existing["id"],
                        ),
                    )
        return saved

    def list_hr_contacts(
        self,
        limit: int = 500,
        search: str = "",
        profile: str = "",
    ) -> list[dict]:
        """Query stored HR contacts with optional search text and hiring-profile filter."""
        clauses: list[str] = []
        params: list[object] = []

        if search.strip():
            like = f"%{search.strip()}%"
            clauses.append(
                "(email LIKE ? OR phone LIKE ? OR hr_name LIKE ? OR company_name LIKE ? OR job_title LIKE ? OR hiring_profile LIKE ?)"
            )
            params.extend([like, like, like, like, like, like])

        if profile.strip():
            clauses.append("hiring_profile LIKE ?")
            params.append(f"%{profile.strip()}%")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT id, hr_name, email, phone, contact_display, company_name,
                   hiring_profile, job_title, location, apply_link, source,
                   first_seen_at, last_seen_at
            FROM hr_contacts
            {where_sql}
            ORDER BY last_seen_at DESC, id DESC
            LIMIT ?
        """
        params.append(limit)

        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]

    def get_distinct_profiles(self) -> list[str]:
        """Return sorted unique hiring profile flags across stored HR contacts."""
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT hiring_profile FROM hr_contacts").fetchall()
        unique: dict[str, str] = {}
        for r in rows:
            for part in str(r["hiring_profile"] or "").split(","):
                clean = part.strip()
                if clean and clean.lower() not in unique:
                    unique[clean.lower()] = clean
        return sorted(unique.values(), key=str.lower)

    def get_stats(self) -> dict:
        with self._lock, self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM hr_contacts").fetchone()[0]
            with_email = conn.execute("SELECT COUNT(*) FROM hr_contacts WHERE email != ''").fetchone()[0]
            with_phone = conn.execute("SELECT COUNT(*) FROM hr_contacts WHERE phone != ''").fetchone()[0]
        profiles = self.get_distinct_profiles()
        return {
            "total_hr_contacts": int(total),
            "with_email": int(with_email),
            "with_phone": int(with_phone),
            "distinct_profiles": len(profiles),
        }
