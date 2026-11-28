from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse

from src.models import CompanyEntry

DEFAULT_COMPANIES_CSV = Path(__file__).resolve().parent.parent / "config" / "companies_india.csv"


def detect_ats_from_url(url: str) -> tuple[str, str]:
    """Infer ATS platform and board token/slug from a career URL."""
    if not url:
        return "generic", ""
    u = url.strip()
    parsed = urlparse(u)
    host = parsed.netloc.lower()
    path_parts = [p for p in parsed.path.split("/") if p]

    if "greenhouse.io" in host:
        token = path_parts[0] if path_parts else ""
        return "greenhouse", token
    if "lever.co" in host:
        token = path_parts[0] if path_parts else ""
        return "lever", token
    if "ashbyhq.com" in host:
        token = path_parts[0] if path_parts else ""
        return "ashby", token
    if "smartrecruiters.com" in host:
        token = path_parts[0] if path_parts else ""
        return "smartrecruiters", token
    if "myworkdayjobs.com" in host:
        return "workday", u

    return "generic", ""


def load_companies(csv_path: str | Path | None = None, limit: int = 5000) -> list[CompanyEntry]:
    """Load up to `limit` enabled companies from the India company registry CSV."""
    path = Path(csv_path) if csv_path else DEFAULT_COMPANIES_CSV
    if not path.exists():
        return []

    entries: list[CompanyEntry] = []
    seen_keys: set[str] = set()

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            name = (row.get("name") or row.get("company") or "").strip()
            career_url = (row.get("career_url") or row.get("url") or "").strip()
            if not name or not career_url:
                continue

            enabled_raw = (row.get("enabled") or "true").strip().lower()
            if enabled_raw in {"false", "0", "no", "disabled"}:
                continue

            ats_type = (row.get("ats_type") or "auto").strip().lower()
            ats_token = (row.get("ats_token") or "").strip()
            if ats_type in {"", "auto"}:
                detected_type, detected_token = detect_ats_from_url(career_url)
                ats_type = detected_type
                if not ats_token:
                    ats_token = detected_token

            dedup_key = f"{name.lower()}::{career_url.lower()}"
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            entries.append(
                CompanyEntry(
                    name=name,
                    career_url=career_url,
                    ats_type=ats_type,
                    ats_token=ats_token,
                    hq_india_city=(row.get("hq_india_city") or row.get("city") or "").strip(),
                    industry=(row.get("industry") or "").strip(),
                    enabled=True,
                )
            )
            if len(entries) >= limit:
                break

    return entries


def merge_companies_into_registry(
    new_rows: Iterable[dict[str, str]],
    target_csv: str | Path | None = None,
) -> tuple[int, int]:
    """Merge external company career rows into companies_india.csv without duplicates.

    Returns (added_count, total_count).
    """
    path = Path(target_csv) if target_csv else DEFAULT_COMPANIES_CSV
    path.parent.mkdir(parents=True, exist_ok=True)

    existing = load_companies(path, limit=50000)
    by_key: dict[str, CompanyEntry] = {
        re.sub(r"[^a-z0-9]", "", c.name.lower()): c for c in existing
    }

    added = 0
    for row in new_rows:
        name = (row.get("name") or row.get("company") or row.get("Company") or "").strip()
        career_url = (row.get("career_url") or row.get("url") or row.get("Career URL") or "").strip()
        if not name or not career_url:
            continue
        if not career_url.startswith(("http://", "https://")):
            career_url = f"https://{career_url}"

        norm_key = re.sub(r"[^a-z0-9]", "", name.lower())
        if norm_key in by_key:
            continue

        ats_type = (row.get("ats_type") or "auto").strip().lower()
        ats_token = (row.get("ats_token") or "").strip()
        if ats_type in {"", "auto"}:
            ats_type, detected_token = detect_ats_from_url(career_url)
            if not ats_token:
                ats_token = detected_token

        by_key[norm_key] = CompanyEntry(
            name=name,
            career_url=career_url,
            ats_type=ats_type,
            ats_token=ats_token,
            hq_india_city=(row.get("hq_india_city") or row.get("city") or "").strip(),
            industry=(row.get("industry") or "").strip(),
            enabled=True,
        )
        added += 1

    all_entries = list(by_key.values())
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["name", "career_url", "ats_type", "ats_token", "hq_india_city", "industry", "enabled"],
        )
        writer.writeheader()
        for entry in all_entries:
            writer.writerow(
                {
                    "name": entry.name,
                    "career_url": entry.career_url,
                    "ats_type": entry.ats_type,
                    "ats_token": entry.ats_token,
                    "hq_india_city": entry.hq_india_city,
                    "industry": entry.industry,
                    "enabled": "true" if entry.enabled else "false",
                }
            )

    return added, len(all_entries)


def parse_uploaded_company_file(file_path: str | Path) -> list[dict[str, str]]:
    """Parse an uploaded CSV or JSON company list."""
    path = Path(file_path)
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [dict(item) for item in data if isinstance(item, dict)]
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]
