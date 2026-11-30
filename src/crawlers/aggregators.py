from __future__ import annotations

import os
from typing import Optional

import httpx

from src.crawlers.base import DEFAULT_HEADERS, parse_experience_range, parse_posted_datetime, strip_html
from src.india_geo import is_india_job
from src.models import JobListing, SourceStatus
from src.portal_session_base import collect_search_keywords


async def _fetch_remotive(client: httpx.AsyncClient, keywords: list[str]) -> list[JobListing]:
    kw_list = collect_search_keywords(keywords, fallback="developer")
    results_by_link: dict[str, JobListing] = {}
    for query in kw_list:
        url = "https://remotive.com/api/remote-jobs"
        params = {"search": query} if query else {}
        resp = await client.get(url, params=params)
        if resp.status_code != 200:
            continue
        data = resp.json()
        for item in data.get("jobs", []):
            loc = str(item.get("candidate_required_location") or "")
            desc = strip_html(str(item.get("description") or ""))
            if not is_india_job(loc, desc) and "worldwide" not in loc.lower() and "anywhere" not in loc.lower():
                continue
            title = str(item.get("title") or "").strip()
            company = str(item.get("company_name") or "").strip()
            apply_link = str(item.get("url") or "").strip()
            if not title or not apply_link or apply_link in results_by_link:
                continue
            posted_raw = str(item.get("publication_date") or "")
            min_e, max_e, exp_lbl = parse_experience_range(desc)
            results_by_link[apply_link] = JobListing(
                title=title,
                company=company or "Unknown",
                apply_link=apply_link,
                source="Remotive (Remote India/Global)",
                location=f"Remote ({loc})" if loc else "Remote (India eligible)",
                designation=title,
                description=desc,
                experience_text=exp_lbl,
                min_exp=min_e,
                max_exp=max_e,
                posted_at=parse_posted_datetime(posted_raw),
                posted_raw=posted_raw,
                salary=str(item.get("salary") or ""),
                is_remote_india=True,
            )
    return list(results_by_link.values())


async def _fetch_adzuna_india(
    client: httpx.AsyncClient,
    keywords: list[str],
    location: str,
) -> list[JobListing]:
    app_id = os.getenv("ADZUNA_APP_ID", "").strip()
    app_key = os.getenv("ADZUNA_APP_KEY", "").strip()
    if not app_id or not app_key:
        return []

    kw_list = collect_search_keywords(keywords, fallback="developer")
    where = location if location and location.lower() != "remote" else "India"
    url = "https://api.adzuna.com/v1/api/jobs/in/search/1"
    results_by_link: dict[str, JobListing] = {}
    for what in kw_list:
        params = {
            "app_id": app_id,
            "app_key": app_key,
            "results_per_page": 50,
            "what": what,
            "where": where,
            "sort_by": "date",
        }
        resp = await client.get(url, params=params)
        if resp.status_code != 200:
            continue
        data = resp.json()
        for item in data.get("results", []):
            title = str(item.get("title") or "").strip()
            company = str((item.get("company") or {}).get("display_name") or "Unknown").strip()
            loc = str((item.get("location") or {}).get("display_name") or "India").strip()
            apply_link = str(item.get("redirect_url") or "").strip()
            desc = strip_html(str(item.get("description") or ""))
            if not title or not apply_link or apply_link in results_by_link:
                continue
            if not is_india_job(loc, desc, source_is_india_board=True):
                continue
            posted_raw = str(item.get("created") or "")
            min_e, max_e, exp_lbl = parse_experience_range(desc)
            results_by_link[apply_link] = JobListing(
                title=title,
                company=company,
                apply_link=apply_link,
                source="Adzuna India",
                location=loc,
                designation=title,
                description=desc,
                experience_text=exp_lbl,
                min_exp=min_e,
                max_exp=max_e,
                posted_at=parse_posted_datetime(posted_raw),
                posted_raw=posted_raw,
            )
    return list(results_by_link.values())


async def _fetch_arbeitnow(client: httpx.AsyncClient) -> list[JobListing]:
    url = "https://www.arbeitnow.com/api/job-board-api"
    resp = await client.get(url)
    if resp.status_code != 200:
        return []
    data = resp.json()
    results: list[JobListing] = []
    for item in data.get("data", []):
        loc = str(item.get("location") or "")
        desc = strip_html(str(item.get("description") or ""))
        if not is_india_job(loc, desc):
            continue
        title = str(item.get("title") or "").strip()
        company = str(item.get("company_name") or "Unknown").strip()
        apply_link = str(item.get("url") or "").strip()
        if not title or not apply_link:
            continue
        posted_at = parse_posted_datetime(item.get("created_at"))
        min_e, max_e, exp_lbl = parse_experience_range(desc)
        results.append(
            JobListing(
                title=title,
                company=company,
                apply_link=apply_link,
                source="Arbeitnow",
                location=loc or "India",
                designation=title,
                description=desc,
                experience_text=exp_lbl,
                min_exp=min_e,
                max_exp=max_e,
                posted_at=posted_at,
                posted_raw=str(item.get("created_at") or ""),
            )
        )
    return results


async def crawl_aggregators(
    keywords: list[str],
    location: str = "India",
    timeout_seconds: float = 15.0,
) -> tuple[list[JobListing], SourceStatus]:
    """Fetch additional India-eligible jobs from public aggregators."""
    jobs: list[JobListing] = []
    errors: list[str] = []

    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, timeout=timeout_seconds, follow_redirects=True) as client:
        for fn_name, coro in [
            ("Remotive", _fetch_remotive(client, keywords)),
            ("Adzuna India", _fetch_adzuna_india(client, keywords, location)),
            ("Arbeitnow", _fetch_arbeitnow(client)),
        ]:
            try:
                jobs.extend(await coro)
            except Exception as exc:
                errors.append(f"{fn_name}: {exc}")

    return jobs, SourceStatus(
        source="Job Aggregators",
        fetched_count=len(jobs),
        status="partial" if errors else "ok",
        message="; ".join(errors) if errors else f"Fetched {len(jobs)} aggregator jobs.",
    )
