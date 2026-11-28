from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from bs4 import BeautifulSoup
from dateutil import parser as dateutil_parser

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-IN,en;q=0.9",
}

<<<<<<< HEAD
=======
MAX_JOB_AGE_DAYS = 45  # 1.5 months


def is_job_within_max_age(
    posted_at: Optional[datetime],
    max_age_days: int = MAX_JOB_AGE_DAYS,
    now: Optional[datetime] = None,
) -> bool:
    """Return False if posted_at is known and older than max_age_days (default 45 days / 1.5 months)."""
    if posted_at is None:
        return True
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    dt = posted_at if posted_at.tzinfo else posted_at.replace(tzinfo=timezone.utc)
    return (ref - dt.astimezone(timezone.utc)) <= timedelta(days=max_age_days)

>>>>>>> main

def strip_html(raw: str, max_len: int = 1200) -> str:
    """Convert HTML snippet to clean plain text."""
    if not raw:
        return ""
    if "<" in raw and ">" in raw:
        soup = BeautifulSoup(raw, "html.parser")
        text = soup.get_text(separator=" ", strip=True)
    else:
        text = raw
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        return text[: max_len - 3].rstrip() + "..."
    return text


def parse_posted_datetime(value: str | int | float | None, now: datetime | None = None) -> Optional[datetime]:
    """Parse relative or absolute dates into timezone-aware UTC datetime."""
    if value is None or value == "":
        return None

    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)

    # Numeric epoch timestamp (seconds or milliseconds)
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
        num = float(value)
        if num > 1e12:
            num /= 1000.0
        try:
            return datetime.fromtimestamp(num, tz=timezone.utc)
        except (OSError, ValueError):
            return None

    text = str(value).strip()
    low = text.lower()

    if any(tok in low for tok in ("just now", "few seconds", "moments ago", "today", "active today", "just posted")):
        return ref
    if "yesterday" in low:
        return ref - timedelta(days=1)

<<<<<<< HEAD
    rel = re.search(r"(\d+)\s*\+?\s*(minute|min|hour|hr|day|week|wk|month|mo)s?\s*(?:ago)?", low)
    if rel:
        amount = int(rel.group(1))
=======
    rel = re.search(r"(\d+(?:\.\d+)?)\s*\+?\s*(minute|min|hour|hr|day|week|wk|month|mo)s?\s*(?:ago)?", low)
    if rel:
        amount = float(rel.group(1))
>>>>>>> main
        unit = rel.group(2)
        if unit in {"minute", "min"}:
            return ref - timedelta(minutes=amount)
        if unit in {"hour", "hr"}:
            return ref - timedelta(hours=amount)
        if unit == "day":
            return ref - timedelta(days=amount)
        if unit in {"week", "wk"}:
            return ref - timedelta(weeks=amount)
        if unit in {"month", "mo"}:
<<<<<<< HEAD
            return ref - timedelta(days=amount * 30)
=======
            return ref - timedelta(days=amount * 30.0)
>>>>>>> main

    try:
        dt = dateutil_parser.parse(text, fuzzy=True)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def parse_experience_range(text: str) -> tuple[Optional[float], Optional[float], str]:
    """Extract (min_exp, max_exp, label) from job title/description/metadata."""
    if not text:
        return None, None, ""

    low = text.lower()
    if "fresher" in low or "0 years" in low or "entry level" in low:
        return 0.0, 1.0, "0-1 yrs"

    # Match ranges like "2-5 years", "3 - 7 yrs", "0 to 2 years"
    range_match = re.search(
        r"\b(\d{1,2})\s*(?:-|to|–)\s*(\d{1,2})\s*\+?\s*(?:years?|yrs?)\b",
        low,
    )
    if range_match:
        lo, hi = float(range_match.group(1)), float(range_match.group(2))
        if lo <= hi <= 40:
            return lo, hi, f"{int(lo)}-{int(hi)} yrs"

    # Match single lower bound like "3+ years", "minimum 4 yrs"
    plus_match = re.search(r"\b(\d{1,2})\s*\+\s*(?:years?|yrs?)\b", low)
    if plus_match:
        lo = float(plus_match.group(1))
        if lo <= 35:
            return lo, lo + 4.0, f"{int(lo)}+ yrs"

    single_match = re.search(r"\b(\d{1,2})\s*(?:years?|yrs?)\s+(?:of\s+)?experience\b", low)
    if single_match:
        lo = float(single_match.group(1))
        if lo <= 35:
            return max(0.0, lo - 1.0), lo + 2.0, f"{int(lo)} yrs"

    return None, None, ""
