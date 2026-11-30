from __future__ import annotations

import asyncio
from urllib.parse import quote_plus

import httpx
from bs4 import BeautifulSoup

from src.crawlers.base import DEFAULT_HEADERS, parse_experience_range, parse_posted_datetime, strip_html
from src.india_geo import is_india_job
from src.models import JobListing, SourceStatus
from src.portal_session_base import collect_search_keywords

# LinkedIn geoId for India
INDIA_GEO_ID = "102713980"


def _map_linkedin_exp(exp_years: float) -> str:
    """Map numeric years of experience to LinkedIn f_E filter codes."""
    if exp_years <= 1:
        return "1,2"  # Internship, Entry level
    if exp_years <= 3:
        return "2,3"  # Entry level, Associate
    if exp_years <= 7:
        return "3,4"  # Associate, Mid-Senior
    return "4,5"      # Mid-Senior, Director


def _parse_linkedin_cards(html: str) -> list[JobListing]:
    soup = BeautifulSoup(html, "html.parser")
    jobs: list[JobListing] = []
    cards = soup.select("li")
    for card in cards:
        title_el = card.select_one("h3.base-search-card__title")
        comp_el = card.select_one("h4.base-search-card__subtitle")
        loc_el = card.select_one("span.job-search-card__location")
        link_el = card.select_one("a.base-card__full-link")
        time_el = card.select_one("time")

        title = title_el.get_text(strip=True) if title_el else ""
        company = comp_el.get_text(strip=True) if comp_el else ""
        loc = loc_el.get_text(strip=True) if loc_el else "India"
        apply_link = link_el["href"].split("?")[0].strip() if link_el and link_el.has_attr("href") else ""

        if not title or not apply_link:
            continue
        if not is_india_job(loc, source_is_india_board=True):
            continue

        posted_raw = ""
        if time_el:
            posted_raw = time_el.get("datetime") or time_el.get_text(strip=True)
        posted_at = parse_posted_datetime(posted_raw)

        jobs.append(
            JobListing(
                title=title,
                company=company or "Unknown",
                apply_link=apply_link,
                source="LinkedIn",
                location=loc or "India",
                designation=title,
                description=f"{title} at {company} - {loc}",
                posted_at=posted_at,
                posted_raw=str(posted_raw),
            )
        )
    return jobs


async def _enrich_linkedin_description(
    client: httpx.AsyncClient,
    job: JobListing,
    semaphore: asyncio.Semaphore,
) -> None:
    """Optionally fetch job detail snippet for richer skill & experience matching."""
    async with semaphore:
        try:
            resp = await client.get(job.apply_link)
            if resp.status_code != 200:
                return
            soup = BeautifulSoup(resp.text, "html.parser")
            desc_el = soup.select_one("div.show-more-less-html__markup") or soup.select_one("div.description__text")
            if desc_el:
                clean = strip_html(str(desc_el), max_len=1400)
                if clean:
                    job.description = clean
                    min_e, max_e, exp_lbl = parse_experience_range(clean)
                    job.min_exp = min_e
                    job.max_exp = max_e
                    job.experience_text = exp_lbl
        except Exception:
            pass


async def crawl_linkedin(
    keywords: list[str],
    location: str = "India",
    experience_years: float = 0.0,
    max_pages: int = 3,
    enrich_top_n: int = 20,
    timeout_seconds: float = 15.0,
) -> tuple[list[JobListing], SourceStatus]:
    """Crawl public LinkedIn India job listings across all keywords sorted freshest-first (sortBy=DD)."""
    kw_list = collect_search_keywords(keywords, fallback="software engineer")
    loc_param = location.strip() if location and "india" in location.lower() else f"{location.strip()}, India"
    if not location or location.strip().lower() == "india":
        loc_param = "India"

    collected_by_link: dict[str, JobListing] = {}
    rate_limited = False
    last_error = ""
    pages_per_kw = max_pages if len(kw_list) <= 2 else max(1, min(max_pages, 2))

    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, timeout=timeout_seconds, follow_redirects=True) as client:
        for kw_query in kw_list:
            for page in range(pages_per_kw):
                start = page * 25
                url = (
                    "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
                    f"?keywords={quote_plus(kw_query)}"
                    f"&location={quote_plus(loc_param)}"
                    f"&geoId={INDIA_GEO_ID}"
                    f"&f_E={quote_plus(_map_linkedin_exp(experience_years))}"
                    f"&sortBy=DD"
                    f"&start={start}"
                )
                try:
                    resp = await client.get(url)
                    if resp.status_code in {403, 429, 999}:
                        rate_limited = True
                        last_error = f"HTTP {resp.status_code}"
                        break
                    if resp.status_code != 200:
                        last_error = f"HTTP {resp.status_code}"
                        break
                    batch = _parse_linkedin_cards(resp.text)
                    if not batch:
                        break
                    for item in batch:
                        collected_by_link[item.apply_link] = item
                    await asyncio.sleep(0.4)
                except Exception as exc:
                    last_error = str(exc)
                    break

        collected = list(collected_by_link.values())
        # Enrich top results with full descriptions for accurate skill filtering
        if collected and enrich_top_n > 0:
            sem = asyncio.Semaphore(5)
            await asyncio.gather(
                *[_enrich_linkedin_description(client, job, sem) for job in collected[:enrich_top_n]],
                return_exceptions=True,
            )

    if rate_limited and not collected:
        return [], SourceStatus(
            source="LinkedIn",
            fetched_count=0,
            status="blocked",
            message=f"LinkedIn rate-limited guest search ({last_error}). Try again later or rely on company career pages.",
        )

    return collected, SourceStatus(
        source="LinkedIn",
        fetched_count=len(collected),
        status="partial" if rate_limited else "ok",
        message=last_error or f"Fetched {len(collected)} LinkedIn India postings across {len(kw_list)} keyword(s).",
    )
