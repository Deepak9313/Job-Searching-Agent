from __future__ import annotations

import asyncio
import json
from typing import Optional
from urllib.parse import quote_plus

import httpx
from bs4 import BeautifulSoup

from src.crawlers.base import (
    DEFAULT_HEADERS,
    MAX_JOB_AGE_DAYS,
    is_job_within_max_age,
    parse_experience_range,
    parse_posted_datetime,
    strip_html,
)
from src.hr_extractor import extract_hr_contacts
from src.india_geo import is_india_job
from src.models import JobListing, SourceStatus
from src.portal_session_base import chunk_keywords_pairs


def _naukri_slug(text: str) -> str:
    return "-".join(part for part in text.lower().replace(",", " ").split() if part)


def _parse_naukri_json(payload: dict) -> list[JobListing]:
    jobs: list[JobListing] = []
    for item in payload.get("jobDetails", []) or []:
        title = str(item.get("title") or "").strip()
        company = str(item.get("companyName") or "Unknown").strip()
        if not title:
            continue

        rel_url = str(item.get("jdURL") or "").strip()
        apply_link = (
            f"https://www.naukri.com{rel_url}"
            if rel_url.startswith("/")
            else (rel_url or "https://www.naukri.com")
        )

        placeholders = item.get("placeholders") or []
        loc = ""
        exp_text = ""
        salary = ""
        for ph in placeholders:
            ptype = str(ph.get("type") or "").lower()
            label = str(ph.get("label") or "").strip()
            if ptype == "location":
                loc = label
            elif ptype == "experience":
                exp_text = label
            elif ptype == "salary":
                salary = label

        if not is_india_job(loc or "India", source_is_india_board=True):
            continue

        desc = strip_html(str(item.get("jobDescription") or ""))
        tags = [str(t).strip() for t in (item.get("tagsAndSkills") or "").split(",") if t.strip()]
        if tags and desc:
            desc = f"{desc} | Key Skills: {', '.join(tags[:12])}"
        elif tags:
            desc = f"Key Skills: {', '.join(tags[:12])}"

        posted_raw = str(item.get("footerPlaceholderLabel") or item.get("createdDate") or "")
        posted_at = parse_posted_datetime(item.get("createdDate") or posted_raw)
        if not is_job_within_max_age(posted_at, max_age_days=MAX_JOB_AGE_DAYS):
            continue
        min_e, max_e, parsed_exp_lbl = parse_experience_range(exp_text)
        hr_info = extract_hr_contacts(desc)

        jobs.append(
            JobListing(
                title=title,
                company=company,
                apply_link=apply_link,
                source="Naukri.com",
                location=loc or "India",
                designation=title,
                description=desc,
                experience_text=exp_text or parsed_exp_lbl,
                min_exp=min_e,
                max_exp=max_e,
                posted_at=posted_at,
                posted_raw=posted_raw,
                salary=salary,
                skills_found=tags,
                hr_contact=str(hr_info["contact_summary"]),
            )
        )
    return jobs


async def crawl_naukri(
    keywords: list[str],
    location: str = "India",
    experience_years: float = 0.0,
    max_pages: int = 3,
    timeout_seconds: float = 15.0,
) -> tuple[list[JobListing], SourceStatus]:
    """Fetch recent India jobs from Naukri.com across all 2-keyword comma-separated pairs."""
    kw_chunks = chunk_keywords_pairs(keywords, pair_size=2)
    loc_clean = (location or "India").split(",")[0].strip()
    if loc_clean.lower() == "remote":
        loc_clean = "India"
    exp_int = max(0, int(round(experience_years)))

    headers = {
        **DEFAULT_HEADERS,
        "Accept": "application/json",
        "appid": "109",
        "systemid": "Naukri",
        "Referer": "https://www.naukri.com/",
    }

    collected_by_link: dict[str, JobListing] = {}
    blocked = False
    last_error = ""

    async with httpx.AsyncClient(headers=headers, timeout=timeout_seconds, follow_redirects=True) as client:
        for kw_query in kw_chunks:
            for page in range(1, max_pages + 1):
                params = {
                    "noOfResults": 25,
                    "urlType": "search_by_keyword",
                    "searchType": "adv",
                    "keyword": kw_query,
                    "location": loc_clean,
                    "experience": exp_int,
                    "pageNo": page,
                    "sort": "date",
                    "seoKey": f"{_naukri_slug(kw_query)}-jobs-in-{_naukri_slug(loc_clean)}",
                }
                api_url = "https://www.naukri.com/jobapi/v3/search"
                try:
                    resp = await client.get(api_url, params=params)
                    if resp.status_code == 200 and "application/json" in resp.headers.get("content-type", ""):
                        page_jobs = _parse_naukri_json(resp.json())
                        for j in page_jobs:
                            collected_by_link[j.apply_link] = j
                        if len(page_jobs) < 10:
                            break
                    else:
                        if resp.status_code in {403, 406, 429}:
                            last_error = f"API HTTP {resp.status_code}"
                        html_url = (
                            f"https://www.naukri.com/{_naukri_slug(kw_query)}-jobs-in-{_naukri_slug(loc_clean)}"
                            f"?k={quote_plus(kw_query)}&l={quote_plus(loc_clean)}&experience={exp_int}"
                            f"&nignbevent_src=jobsearchDeskGNB"
                        )
                        html_resp = await client.get(html_url, headers=DEFAULT_HEADERS)
                        if html_resp.status_code in {403, 406, 429}:
                            blocked = True
                            last_error = f"HTTP {html_resp.status_code}"
                            break
                        if html_resp.status_code == 200:
                            soup = BeautifulSoup(html_resp.text, "html.parser")
                            for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
                                try:
                                    data = json.loads(script.string or "{}")
                                    if isinstance(data, dict) and data.get("@type") == "ItemList":
                                        for elem in data.get("itemListElement", []):
                                            url = str(elem.get("url") or "")
                                            name = str(elem.get("name") or "").strip()
                                            if name and url:
                                                collected_by_link[url] = JobListing(
                                                    title=name,
                                                    company="Naukri Listing",
                                                    apply_link=url,
                                                    source="Naukri.com",
                                                    location=loc_clean,
                                                    designation=name,
                                                    description=f"{name} in {loc_clean}",
                                                )
                                except json.JSONDecodeError:
                                    continue
                    await asyncio.sleep(0.5)
                except Exception as exc:
                    last_error = str(exc)
                    break

    collected = list(collected_by_link.values())
    if blocked and not collected:
        return [], SourceStatus(
            source="Naukri.com",
            fetched_count=0,
            status="blocked",
            message=f"Naukri rate-limited/blocked automated request ({last_error}). Use direct company career pages & LinkedIn.",
        )

    return collected, SourceStatus(
        source="Naukri.com",
        fetched_count=len(collected),
        status="partial" if blocked else "ok",
        message=last_error or f"Fetched {len(collected)} Naukri India listings across {len(kw_chunks)} 2-keyword pair(s).",
    )
