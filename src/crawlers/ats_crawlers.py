from __future__ import annotations

import asyncio
import json
import re
from typing import Callable, Optional
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from src.crawlers.base import DEFAULT_HEADERS, parse_experience_range, parse_posted_datetime, strip_html
from src.india_geo import is_india_job
from src.models import CompanyEntry, JobListing, SourceStatus

_JOB_LINK_HINT = re.compile(
    r"(job|career|opening|position|role|apply|requisition|vacancy|engineer|developer|analyst|manager)",
    re.IGNORECASE,
)


def _extract_json_ld_jobs(html: str, base_url: str, company: CompanyEntry) -> list[JobListing]:
    """Parse schema.org/JobPosting JSON-LD blocks embedded in career pages."""
    soup = BeautifulSoup(html, "html.parser")
    jobs: list[JobListing] = []
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text() or ""
        if not raw.strip():
            continue
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue

        items = payload if isinstance(payload, list) else [payload]
        expanded: list[dict] = []
        for item in items:
            if isinstance(item, dict) and "@graph" in item and isinstance(item["@graph"], list):
                expanded.extend(g for g in item["@graph"] if isinstance(g, dict))
            elif isinstance(item, dict):
                expanded.append(item)

        for node in expanded:
            node_type = str(node.get("@type", "")).lower()
            if "jobposting" not in node_type:
                continue
            title = str(node.get("title") or node.get("name") or "").strip()
            if not title:
                continue

            loc_str = _parse_jsonld_location(node.get("jobLocation"), company.hq_india_city)
            desc = strip_html(str(node.get("description") or ""))
            if not is_india_job(loc_str, desc, source_is_india_board=bool(company.hq_india_city)):
                continue

            apply_url = str(node.get("url") or base_url).strip()
            if apply_url.startswith("/"):
                apply_url = urljoin(base_url, apply_url)

            posted_raw = str(node.get("datePosted") or "")
            posted_at = parse_posted_datetime(posted_raw)
            min_e, max_e, exp_lbl = parse_experience_range(desc)
            jobs.append(
                JobListing(
                    title=title,
                    company=company.name,
                    apply_link=apply_url,
                    source="Career Page",
                    location=loc_str or company.hq_india_city or "India",
                    designation=title,
                    description=desc,
                    experience_text=exp_lbl,
                    min_exp=min_e,
                    max_exp=max_e,
                    posted_at=posted_at,
                    posted_raw=posted_raw,
                )
            )
    return jobs


def _parse_jsonld_location(job_location: object, fallback_city: str) -> str:
    if isinstance(job_location, list) and job_location:
        parts = [_parse_jsonld_location(x, "") for x in job_location]
        joined = ", ".join(p for p in parts if p)
        return joined or fallback_city
    if isinstance(job_location, dict):
        addr = job_location.get("address", {})
        if isinstance(addr, dict):
            vals = [
                str(addr.get("addressLocality") or "").strip(),
                str(addr.get("addressRegion") or "").strip(),
                str(addr.get("addressCountry") or "").strip(),
            ]
            cleaned = ", ".join(v for v in vals if v)
            return cleaned or fallback_city
        return str(job_location.get("name") or fallback_city)
    if isinstance(job_location, str):
        return job_location.strip() or fallback_city
    return fallback_city


async def _fetch_greenhouse(client: httpx.AsyncClient, company: CompanyEntry) -> list[JobListing]:
    token = company.ats_token or urlparse(company.career_url).path.strip("/").split("/")[0]
    if not token:
        return []
    url = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"
    resp = await client.get(url)
    if resp.status_code != 200:
        return []
    data = resp.json()
    results: list[JobListing] = []
    for item in data.get("jobs", []):
        loc = (item.get("location") or {}).get("name", "")
        desc = strip_html(item.get("content") or "")
        if not is_india_job(loc, desc):
            continue
        title = (item.get("title") or "").strip()
        apply_link = (item.get("absolute_url") or company.career_url).strip()
        posted_raw = str(item.get("updated_at") or item.get("first_published") or "")
        min_e, max_e, exp_lbl = parse_experience_range(desc)
        results.append(
            JobListing(
                title=title,
                company=company.name,
                apply_link=apply_link,
                source="Career Page (Greenhouse)",
                location=loc or "India",
                designation=title,
                description=desc,
                experience_text=exp_lbl,
                min_exp=min_e,
                max_exp=max_e,
                posted_at=parse_posted_datetime(posted_raw),
                posted_raw=posted_raw,
            )
        )
    return results


async def _fetch_lever(client: httpx.AsyncClient, company: CompanyEntry) -> list[JobListing]:
    token = company.ats_token or urlparse(company.career_url).path.strip("/").split("/")[0]
    if not token:
        return []
    url = f"https://api.lever.co/v0/postings/{token}?mode=json"
    resp = await client.get(url)
    if resp.status_code != 200:
        return []
    items = resp.json()
    if not isinstance(items, list):
        return []
    results: list[JobListing] = []
    for item in items:
        cats = item.get("categories") or {}
        loc = cats.get("location") or ", ".join(cats.get("allLocations") or [])
        desc = strip_html(item.get("descriptionPlain") or item.get("description") or "")
        if not is_india_job(loc, desc):
            continue
        title = (item.get("text") or "").strip()
        apply_link = (item.get("applyUrl") or item.get("hostedUrl") or company.career_url).strip()
        created_at = item.get("createdAt")
        min_e, max_e, exp_lbl = parse_experience_range(desc)
        results.append(
            JobListing(
                title=title,
                company=company.name,
                apply_link=apply_link,
                source="Career Page (Lever)",
                location=loc or "India",
                designation=title,
                description=desc,
                experience_text=exp_lbl,
                min_exp=min_e,
                max_exp=max_e,
                posted_at=parse_posted_datetime(created_at),
                posted_raw=str(created_at or ""),
            )
        )
    return results


async def _fetch_ashby(client: httpx.AsyncClient, company: CompanyEntry) -> list[JobListing]:
    token = company.ats_token or urlparse(company.career_url).path.strip("/").split("/")[0]
    if not token:
        return []
    url = f"https://api.ashbyhq.com/posting-api/job-board/{token}"
    resp = await client.get(url)
    if resp.status_code != 200:
        return []
    data = resp.json()
    results: list[JobListing] = []
    for item in data.get("jobs", []):
        loc = str(item.get("location") or "")
        if item.get("isRemote") and "india" in loc.lower():
            loc = f"{loc} (Remote)"
        desc = strip_html(item.get("descriptionPlain") or item.get("descriptionHtml") or "")
        if not is_india_job(loc, desc):
            continue
        title = (item.get("title") or "").strip()
        apply_link = (item.get("applyUrl") or item.get("jobUrl") or company.career_url).strip()
        posted_raw = str(item.get("publishedAt") or "")
        min_e, max_e, exp_lbl = parse_experience_range(desc)
        results.append(
            JobListing(
                title=title,
                company=company.name,
                apply_link=apply_link,
                source="Career Page (Ashby)",
                location=loc or "India",
                designation=title,
                description=desc,
                experience_text=exp_lbl,
                min_exp=min_e,
                max_exp=max_e,
                posted_at=parse_posted_datetime(posted_raw),
                posted_raw=posted_raw,
            )
        )
    return results


async def _fetch_smartrecruiters(client: httpx.AsyncClient, company: CompanyEntry) -> list[JobListing]:
    token = company.ats_token or urlparse(company.career_url).path.strip("/").split("/")[0]
    if not token:
        return []
    url = f"https://api.smartrecruiters.com/v1/companies/{token}/postings?country=in&limit=100"
    resp = await client.get(url)
    if resp.status_code != 200:
        return []
    data = resp.json()
    results: list[JobListing] = []
    for item in data.get("content", []):
        loc_obj = item.get("location") or {}
        loc = ", ".join(p for p in [loc_obj.get("city"), loc_obj.get("region"), loc_obj.get("country")] if p)
        if not is_india_job(loc or "India", source_is_india_board=True):
            continue
        title = (item.get("name") or "").strip()
        job_id = item.get("id") or ""
        apply_link = f"https://jobs.smartrecruiters.com/{token}/{job_id}" if job_id else company.career_url
        posted_raw = str(item.get("releasedDate") or "")
        exp_level = (item.get("experienceLevel") or {}).get("label", "")
        results.append(
            JobListing(
                title=title,
                company=company.name,
                apply_link=apply_link,
                source="Career Page (SmartRecruiters)",
                location=loc or "India",
                designation=title,
                description=f"{title} ({exp_level}) at {company.name} - {loc}".strip(),
                experience_text=exp_level,
                posted_at=parse_posted_datetime(posted_raw),
                posted_raw=posted_raw,
            )
        )
    return results


async def _fetch_workday(client: httpx.AsyncClient, company: CompanyEntry, keywords: list[str]) -> list[JobListing]:
    """Query Workday CXS endpoint inferred from myworkdayjobs.com URL."""
    parsed = urlparse(company.career_url)
    host = parsed.netloc
    parts = [p for p in parsed.path.split("/") if p]
    if not host or not parts:
        return []

    tenant = host.split(".")[0]
    # Handle URLs like /en-US/Careers or /Careers
    site = parts[1] if len(parts) >= 2 and re.match(r"^[a-z]{2}(-[A-Z]{2})?$", parts[0]) else parts[0]
    api_url = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    payload = {
        "appliedFacets": {},
        "limit": 20,
        "offset": 0,
        "searchText": " ".join(keywords[:3]) if keywords else "India",
    }
    resp = await client.post(api_url, json=payload, headers={"Accept": "application/json"})
    if resp.status_code != 200:
        return []
    data = resp.json()
    results: list[JobListing] = []
    for item in data.get("jobPostings", []):
        loc = str(item.get("locationsText") or "")
        title = str(item.get("title") or "").strip()
        if not title or not is_india_job(loc):
            continue
        ext_path = str(item.get("externalPath") or "")
        apply_link = f"https://{host}/{site}{ext_path}" if ext_path else company.career_url
        posted_raw = str(item.get("postedOn") or "")
        results.append(
            JobListing(
                title=title,
                company=company.name,
                apply_link=apply_link,
                source="Career Page (Workday)",
                location=loc or "India",
                designation=title,
                description=f"{title} at {company.name} ({loc})",
                posted_at=parse_posted_datetime(posted_raw),
                posted_raw=posted_raw,
            )
        )
    return results


async def _fetch_generic_career_page(
    client: httpx.AsyncClient,
    company: CompanyEntry,
    keywords: list[str],
) -> list[JobListing]:
    """Scrape generic career pages via JSON-LD JobPosting and ATS iframe/link discovery."""
    resp = await client.get(company.career_url, follow_redirects=True)
    if resp.status_code != 200 or not resp.text:
        return []

    html = resp.text
    # 1. Check if the career page redirects or embeds a supported ATS board
    ats_embed = re.search(
        r"https?://(?:boards\.greenhouse\.io|jobs\.lever\.co|jobs\.ashbyhq\.com|jobs\.smartrecruiters\.com)/[A-Za-z0-9_.-]+",
        html,
    )
    if ats_embed:
        embedded_url = ats_embed.group(0)
        sub_company = CompanyEntry(
            name=company.name,
            career_url=embedded_url,
            hq_india_city=company.hq_india_city,
        )
        if "greenhouse.io" in embedded_url:
            found = await _fetch_greenhouse(client, sub_company)
            if found:
                return found
        elif "lever.co" in embedded_url:
            found = await _fetch_lever(client, sub_company)
            if found:
                return found
        elif "ashbyhq.com" in embedded_url:
            found = await _fetch_ashby(client, sub_company)
            if found:
                return found
        elif "smartrecruiters.com" in embedded_url:
            found = await _fetch_smartrecruiters(client, sub_company)
            if found:
                return found

    # 2. Extract structured schema.org JobPosting JSON-LD
    json_ld_jobs = _extract_json_ld_jobs(html, str(resp.url), company)
    if json_ld_jobs:
        return json_ld_jobs

    # 3. Heuristic anchor extraction for career pages listing open roles directly
    soup = BeautifulSoup(html, "html.parser")
    kw_lower = [k.lower() for k in keywords if k.strip()]
    results: list[JobListing] = []
    seen_urls: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        text = " ".join(anchor.get_text(" ", strip=True).split())
        if len(text) < 6 or len(text) > 120:
            continue
        href = urljoin(str(resp.url), anchor["href"])
        if href in seen_urls or not href.startswith(("http://", "https://")):
            continue
        if not (_JOB_LINK_HINT.search(text) or _JOB_LINK_HINT.search(href)):
            continue
        # Require either keyword hit or explicit role title + India HQ context
        text_low = text.lower()
        if kw_lower and not any(k in text_low for k in kw_lower):
            continue
        loc = company.hq_india_city or "India"
        if not is_india_job(loc, text, source_is_india_board=bool(company.hq_india_city)):
            continue
        seen_urls.add(href)
        results.append(
            JobListing(
                title=text,
                company=company.name,
                apply_link=href,
                source="Career Page",
                location=loc,
                designation=text,
                description=f"{text} opening at {company.name} ({loc})",
            )
        )
        if len(results) >= 15:
            break

    return results


async def crawl_single_company(
    client: httpx.AsyncClient,
    company: CompanyEntry,
    keywords: list[str],
    semaphore: asyncio.Semaphore,
) -> list[JobListing]:
    """Crawl one company career page/ATS safely under concurrency semaphore."""
    async with semaphore:
        try:
            ats = company.ats_type.lower()
            if ats == "greenhouse":
                return await _fetch_greenhouse(client, company)
            if ats == "lever":
                return await _fetch_lever(client, company)
            if ats == "ashby":
                return await _fetch_ashby(client, company)
            if ats == "smartrecruiters":
                return await _fetch_smartrecruiters(client, company)
            if ats == "workday":
                return await _fetch_workday(client, company, keywords)
            return await _fetch_generic_career_page(client, company, keywords)
        except Exception:
            return []


async def crawl_company_career_pages(
    companies: list[CompanyEntry],
    keywords: list[str],
    max_concurrency: int = 40,
    timeout_seconds: float = 15.0,
    progress_cb: Optional[Callable[[int, int, int, str], None]] = None,
) -> tuple[list[JobListing], SourceStatus]:
    """Crawl up to 5,000+ company career pages concurrently with live per-company progress."""
    if not companies:
        return [], SourceStatus(source="Company Career Pages", status="skipped", message="No companies loaded.")

    semaphore = asyncio.Semaphore(max(1, max_concurrency))
    limits = httpx.Limits(max_keepalive_connections=max_concurrency, max_connections=max_concurrency * 2)
    all_jobs: list[JobListing] = []
    completed = 0
    total = len(companies)

    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, timeout=timeout_seconds, limits=limits) as client:
        async def _tracked_crawl(comp: CompanyEntry) -> tuple[str, list[JobListing]]:
            jobs = await crawl_single_company(client, comp, keywords, semaphore)
            return comp.name, jobs

        tasks = [asyncio.create_task(_tracked_crawl(comp)) for comp in companies]
        for fut in asyncio.as_completed(tasks):
            comp_name = ""
            try:
                comp_name, res = await fut
                if isinstance(res, list):
                    all_jobs.extend(res)
            except Exception:
                pass
            completed += 1
            if progress_cb and (completed == 1 or completed == total or completed % 3 == 0):
                progress_cb(completed, total, len(all_jobs), comp_name)

    status = SourceStatus(
        source=f"Company Career Pages ({total} companies)",
        fetched_count=len(all_jobs),
        status="ok",
        message=f"Scanned {total} company career targets across India.",
    )
    return all_jobs, status
