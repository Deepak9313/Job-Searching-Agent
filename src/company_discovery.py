from __future__ import annotations

import asyncio
import re
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from src.crawlers.base import DEFAULT_HEADERS
from src.database import JobDatabase
from src.models import CompanyEntry, JobListing

# Built-in curated list of well-known Indian & global-in-India employers/slugs
# continuously probed against ATS boards & career paths in the background.
DISCOVERY_CANDIDATE_COMPANIES: list[tuple[str, str, str]] = [
    ("CRED", "cred", "Bengaluru"),
    ("Razorpay", "razorpay", "Bengaluru"),
    ("Groww", "groww", "Bengaluru"),
    ("PhonePe", "phonepe", "Bengaluru"),
    ("Postman", "postman", "Bengaluru"),
    ("BrowserStack", "browserstack", "Mumbai"),
    ("Chargebee", "chargebee", "Chennai"),
    ("CleverTap", "clevertap", "Mumbai"),
    ("Meesho", "meesho", "Bengaluru"),
    ("Zepto", "zepto", "Mumbai"),
    ("ShareChat", "sharechat", "Bengaluru"),
    ("Khatabook", "khatabook", "Bengaluru"),
    ("Zeta", "zeta", "Bengaluru"),
    ("Airtable", "airtable", "Bengaluru"),
    ("Confluent", "confluent", "Bengaluru"),
    ("Cohesity", "cohesity", "Bengaluru"),
    ("Elastic", "elastic", "Bengaluru"),
    ("GitLab", "gitlab", "Remote India"),
    ("MongoDB", "mongodb", "Bengaluru"),
    ("Twilio", "twilio", "Bengaluru"),
    ("Okta", "okta", "Bengaluru"),
    ("Cloudflare", "cloudflare", "Bengaluru"),
    ("Datadog", "datadog", "Bengaluru"),
    ("Grafana Labs", "grafanalabs", "Remote India"),
    ("HashiCorp", "hashicorp", "Remote India"),
    ("Snyk", "snyk", "Bengaluru"),
    ("SentinelOne", "sentinelone", "Bengaluru"),
    ("CrowdStrike", "crowdstrike", "Pune"),
    ("Zscaler", "zscaler", "Bengaluru"),
    ("Nutanix", "nutanix", "Bengaluru"),
    ("Pure Storage", "purestorage", "Bengaluru"),
    ("Snowflake", "snowflake", "Pune"),
    ("Airbyte", "airbyte", "Remote India"),
    ("dbt Labs", "dbtlabs", "Remote India"),
    ("Fivetran", "fivetran", "Bengaluru"),
    ("Celonis", "celonis", "Bengaluru"),
    ("ThoughtSpot", "thoughtspot", "Bengaluru"),
    ("Druva", "druva", "Pune"),
    ("Tekion", "tekion", "Bengaluru"),
    ("Spotnana", "spotnana", "Bengaluru"),
    ("Observe.AI", "observeai", "Bengaluru"),
    ("Mindtickle", "mindtickle", "Pune"),
    ("Amagi", "amagi", "Bengaluru"),
    ("HighRadius", "highradius", "Hyderabad"),
    ("Zenoti", "zenoti", "Hyderabad"),
    ("Gupshup", "gupshup", "Mumbai"),
    ("Darwinbox", "darwinbox", "Hyderabad"),
    ("Vimeo", "vimeo", "Bengaluru"),
    ("Gojek", "gojek", "Bengaluru"),
    ("Grab", "grab", "Bengaluru"),
    ("Agoda", "agoda", "Gurugram"),
    ("Expedia", "expedia", "Gurugram"),
    ("Booking.com", "booking", "Bengaluru"),
    ("Coursera", "coursera", "Gurugram"),
    ("Udemy", "udemy", "Gurugram"),
    ("Duolingo", "duolingo", "Bengaluru"),
    ("Reddit", "reddit", "Bengaluru"),
    ("Pinterest", "pinterest", "Bengaluru"),
    ("Discord", "discord", "Remote India"),
    ("Figma", "figma", "Bengaluru"),
    ("Canva", "canva", "Bengaluru"),
    ("Miro", "miro", "Bengaluru"),
    ("Asana", "asana", "Bengaluru"),
    ("Atlassian", "atlassian", "Bengaluru"),
    ("Notion", "notion", "Hyderabad"),
    ("Linear", "linear", "Remote India"),
    ("Vercel", "vercel", "Remote India"),
    ("Supabase", "supabase", "Remote India"),
    ("Retool", "retool", "Remote India"),
    ("Scale AI", "scaleai", "Remote India"),
    ("Weights & Biases", "wandb", "Remote India"),
    ("Hugging Face", "huggingface", "Remote India"),
    ("Cohere", "cohere", "Remote India"),
    ("Anthropic", "anthropic", "Remote India"),
    ("Perplexity", "perplexity", "Remote India"),
    ("Cimpress", "cimpress", "Ahmedabad"),
    ("toast", "toast", "Bengaluru"),
    ("Plaid", "plaid", "Remote India"),
    ("Brex", "brex", "Remote India"),
    ("Ripple", "ripple", "Bengaluru"),
    ("Chime", "chime", "Remote India"),
    ("Wise", "wise", "Hyderabad"),
    ("Revolut", "revolut", "Bengaluru"),
    ("Niyo", "niyo", "Bengaluru"),
    ("Open Financial", "open", "Bengaluru"),
    ("BharatPe", "bharatpe", "Gurugram"),
    ("Lendingkart", "lendingkart", "Ahmedabad"),
    ("KreditBee", "kreditbee", "Bengaluru"),
    ("Navi", "navi", "Bengaluru"),
    ("Jupiter", "jupiter", "Bengaluru"),
    ("Smallcase", "smallcase", "Bengaluru"),
    ("CoinDCX", "coindcx", "Mumbai"),
    ("CoinSwitch", "coinswitch", "Bengaluru"),
    ("Polygon", "polygon", "Bengaluru"),
    ("Ather Energy", "atherenergy", "Bengaluru"),
    ("Ola Electric", "olaelectric", "Bengaluru"),
    ("BluSmart", "blusmart", "Gurugram"),
    ("Porter", "porter", "Bengaluru"),
    ("Shadowfax", "shadowfax", "Bengaluru"),
    ("Shiprocket", "shiprocket", "Gurugram"),
    ("BlackBuck", "blackbuck", "Bengaluru"),
    ("Udaan", "udaan", "Bengaluru"),
    ("Moglix", "moglix", "Noida"),
    ("Infra.Market", "inframarket", "Mumbai"),
    ("Zetwerk", "zetwerk", "Bengaluru"),
    ("OfBusiness", "ofbusiness", "Gurugram"),
    ("Unacademy", "unacademy", "Bengaluru"),
    ("PhysicsWallah", "physicswallah", "Noida"),
    ("upGrad", "upgrad", "Mumbai"),
    ("Eruditus", "eruditus", "Mumbai"),
    ("Scaler", "scaler", "Bengaluru"),
    ("Vedantu", "vedantu", "Bengaluru"),
    ("PharmEasy", "pharmeasy", "Mumbai"),
    ("Tata 1mg", "1mg", "Gurugram"),
    ("Practo", "practo", "Bengaluru"),
    ("Pristyn Care", "pristyncare", "Gurugram"),
    ("HealthifyMe", "healthifyme", "Bengaluru"),
    ("Cult.fit", "cultfit", "Bengaluru"),
    ("NoBroker", "nobroker", "Bengaluru"),
    ("Magicbricks", "magicbricks", "Noida"),
    ("Housing.com", "housing", "Gurugram"),
    ("99acres", "99acres", "Noida"),
    ("CarDekho", "cardekho", "Jaipur"),
    ("Droom", "droom", "Gurugram"),
    ("boAt", "boat", "Delhi"),
    ("Mamaearth", "mamaearth", "Gurugram"),
    ("Licious", "licious", "Bengaluru"),
    ("Country Delight", "countrydelight", "Gurugram"),
    ("BigBasket", "bigbasket", "Bengaluru"),
    ("Blinkit", "blinkit", "Gurugram"),
    ("Purplle", "purplle", "Mumbai"),
    ("Myntra", "myntra", "Bengaluru"),
    ("Ajio", "ajio", "Bengaluru"),
    ("Ixigo", "ixigo", "Gurugram"),
    ("EaseMyTrip", "easemytrip", "Delhi"),
    ("Cleartrip", "cleartrip", "Bengaluru"),
    ("Yatra", "yatra", "Gurugram"),
    ("RedBus", "redbus", "Bengaluru"),
    ("BookMyShow", "bookmyshow", "Mumbai"),
    ("Games24x7", "games24x7", "Mumbai"),
    ("WinZO", "winzo", "Delhi"),
    ("Mobile Premier League", "mpl", "Bengaluru"),
    ("Nazara", "nazara", "Mumbai"),
    ("RateGain", "rategain", "Noida"),
    ("Route Mobile", "routemobile", "Mumbai"),
    ("Tanla", "tanla", "Hyderabad"),
    ("Keka", "keka", "Hyderabad"),
    ("Leadsquared", "leadsquared", "Bengaluru"),
    ("Wingify", "wingify", "Delhi"),
    ("VWO", "vwo", "Delhi"),
    ("BrowserStack", "browserstack", "Mumbai"),
    ("LambdaTest", "lambdatest", "Noida"),
    ("TestSigma", "testsigma", "Bengaluru"),
    ("Kore.ai", "koreai", "Hyderabad"),
    ("Haptik", "haptik", "Mumbai"),
    ("Gupshup", "gupshup", "Mumbai"),
    ("Exotel", "exotel", "Bengaluru"),
    ("Kaleyra", "kaleyra", "Bengaluru"),
    ("Hevo Data", "hevodata", "Bengaluru"),
    ("Atlan", "atlan", "Delhi"),
    ("Sprinto", "sprinto", "Bengaluru"),
    ("Scrut Automation", "scrut", "Bengaluru"),
    ("Rocketlane", "rocketlane", "Chennai"),
    ("Signzy", "signzy", "Bengaluru"),
    ("Bureau", "bureau", "Bengaluru"),
    ("Perfios", "perfios", "Bengaluru"),
    ("Setu", "setu", "Bengaluru"),
    ("Finbox", "finbox", "Bengaluru"),
    ("Rupifi", "rupifi", "Bengaluru"),
    ("Karza", "karza", "Mumbai"),
    ("M2P Fintech", "m2pfintech", "Chennai"),
    ("RazorpayX", "razorpayx", "Bengaluru"),
]


def _slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


async def probe_ats_for_company(
    client: httpx.AsyncClient,
    company_name: str,
    slug: str | None = None,
    hq_city: str = "",
) -> CompanyEntry | None:
    """Probe public ATS boards (Greenhouse, Lever, Ashby, SmartRecruiters) for a company."""
    clean_slug = slug or _slugify(company_name)
    if not clean_slug or len(clean_slug) < 2:
        return None

    candidates = [
        ("greenhouse", f"https://boards-api.greenhouse.io/v1/boards/{clean_slug}/jobs", f"https://boards.greenhouse.io/{clean_slug}"),
        ("lever", f"https://api.lever.co/v0/postings/{clean_slug}?mode=json", f"https://jobs.lever.co/{clean_slug}"),
        ("ashby", f"https://api.ashbyhq.com/posting-api/job-board/{clean_slug}", f"https://jobs.ashbyhq.com/{clean_slug}"),
        ("smartrecruiters", f"https://api.smartrecruiters.com/v1/companies/{clean_slug}/postings?limit=1", f"https://jobs.smartrecruiters.com/{clean_slug}"),
    ]

    for ats_type, api_url, board_url in candidates:
        try:
            resp = await client.get(api_url)
            if resp.status_code == 200:
                return CompanyEntry(
                    name=company_name,
                    career_url=board_url,
                    ats_type=ats_type,
                    ats_token=clean_slug,
                    hq_india_city=hq_city,
                    enabled=True,
                )
        except Exception:
            continue
    return None


async def probe_domain_career_url(
    client: httpx.AsyncClient,
    company_name: str,
    website_url: str,
    hq_city: str = "",
) -> CompanyEntry | None:
    """Given an official company website, locate its career page or embedded ATS URL."""
    if not website_url:
        return None
    if not website_url.startswith(("http://", "https://")):
        website_url = f"https://{website_url}"
    parsed = urlparse(website_url)
    base = f"{parsed.scheme}://{parsed.netloc}"

    # 1. Try common direct career endpoints
    for suffix in ("/careers", "/jobs", "/careers/", "/about/careers"):
        candidate = urljoin(base, suffix)
        try:
            resp = await client.get(candidate, follow_redirects=True)
            if resp.status_code == 200 and len(resp.text) > 500:
                final_url = str(resp.url)
                # Check if page links to an ATS
                ats_match = re.search(
                    r"https?://(?:boards\.greenhouse\.io|jobs\.lever\.co|jobs\.ashbyhq\.com|jobs\.smartrecruiters\.com)/[A-Za-z0-9_.-]+",
                    resp.text,
                )
                return CompanyEntry(
                    name=company_name,
                    career_url=ats_match.group(0) if ats_match else final_url,
                    ats_type="auto",
                    hq_india_city=hq_city,
                    enabled=True,
                )
        except Exception:
            continue

    # 2. Fetch homepage and search for 'careers' / 'jobs' link in header/footer
    try:
        resp = await client.get(base, follow_redirects=True)
        if resp.status_code == 200:
            soup = BeautifulSoup(resp.text, "html.parser")
            for a in soup.find_all("a", href=True):
                txt = (a.get_text(" ", strip=True) or "").lower()
                href = a["href"]
                if any(w in txt for w in ("career", "careers", "jobs", "hiring", "join us")) or "career" in href.lower():
                    resolved = urljoin(str(resp.url), href)
                    if resolved.startswith(("http://", "https://")):
                        return CompanyEntry(
                            name=company_name,
                            career_url=resolved,
                            ats_type="auto",
                            hq_india_city=hq_city,
                            enabled=True,
                        )
    except Exception:
        pass

    return None


async def discover_companies_from_wikidata(
    client: httpx.AsyncClient,
    offset: int = 0,
    limit: int = 80,
) -> list[tuple[str, str, str]]:
    """Query Wikidata public SPARQL for Indian companies/tech firms and their official websites."""
    sparql = f"""
    SELECT ?companyLabel ?website ?cityLabel WHERE {{
      ?company wdt:P17 wd:Q668 ;
               wdt:P856 ?website .
      {{ ?company wdt:P31/wdt:P279* wd:Q4830453 . }}
      UNION
      {{ ?company wdt:P31/wdt:P279* wd:Q783794 . }}
      OPTIONAL {{ ?company wdt:P159 ?city . }}
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
    }}
    LIMIT {int(limit)}
    OFFSET {int(offset)}
    """
    try:
        resp = await client.get(
            "https://query.wikidata.org/sparql",
            params={"query": sparql, "format": "json"},
            headers={
                **DEFAULT_HEADERS,
                "Accept": "application/sparql-results+json",
                "User-Agent": "IndiaJobHunterBot/1.0 (https://github.com)",
            },
            timeout=20.0,
        )
        if resp.status_code != 200:
            return []
        bindings = resp.json().get("results", {}).get("bindings", [])
        results: list[tuple[str, str, str]] = []
        for row in bindings:
            name = (row.get("companyLabel") or {}).get("value", "").strip()
            website = (row.get("website") or {}).get("value", "").strip()
            city = (row.get("cityLabel") or {}).get("value", "").strip()
            if name and website and not re.match(r"^Q\d+$", name):
                results.append((name, website, city))
        return results
    except Exception:
        return []


async def discover_companies_from_jobs(
    db: JobDatabase,
    jobs: list[JobListing],
    max_probe: int = 25,
) -> int:
    """Whenever jobs mention new company names, discover & save their career pages to SQLite."""
    unknown: list[tuple[str, str]] = []
    seen: set[str] = set()
    for job in jobs:
        comp = (job.company or "").strip()
        if not comp or comp.lower() in {"unknown", "naukri listing"}:
            continue
        key = _slugify(comp)
        if not key or key in seen or db.company_exists(comp):
            continue
        seen.add(key)
        unknown.append((comp, job.location or ""))
        if len(unknown) >= max_probe:
            break

    if not unknown:
        return 0

    sem = asyncio.Semaphore(10)
    discovered_entries: list[CompanyEntry] = []

    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, timeout=10.0, follow_redirects=True) as client:
        async def _resolve(name: str, loc: str) -> CompanyEntry | None:
            async with sem:
                entry = await probe_ats_for_company(client, name, hq_city=loc)
                if entry:
                    return entry
                slug = _slugify(name)
                # Try standard .in / .com career endpoints
                for domain in (f"https://{slug}.com", f"https://{slug}.in"):
                    found = await probe_domain_career_url(client, name, domain, hq_city=loc)
                    if found:
                        return found
                return None

        results = await asyncio.gather(*[_resolve(n, l) for n, l in unknown], return_exceptions=True)
        for res in results:
            if isinstance(res, CompanyEntry):
                discovered_entries.append(res)

    if discovered_entries:
        return db.upsert_companies(discovered_entries, source_discovered="job_board_discovery")
    return 0


async def run_discovery_batch(db: JobDatabase, batch_size: int = 30) -> tuple[int, str]:
    """Run one background discovery batch (built-in candidate ATS probing + Wikidata India companies)."""
    added_total = 0
    sem = asyncio.Semaphore(12)

    cursor = int(db.get_state("discovery_candidate_cursor", "0") or 0)
    wiki_offset = int(db.get_state("wikidata_offset", "0") or 0)

    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, timeout=12.0, follow_redirects=True) as client:
        # 1. Probe curated candidate list slice
        if cursor < len(DISCOVERY_CANDIDATE_COMPANIES):
            slice_items = DISCOVERY_CANDIDATE_COMPANIES[cursor : cursor + batch_size]
            new_cursor = cursor + len(slice_items)
            db.set_state("discovery_candidate_cursor", str(new_cursor))

            async def _probe_candidate(item: tuple[str, str, str]) -> CompanyEntry | None:
                name, slug, city = item
                if db.company_exists(name):
                    return None
                async with sem:
                    entry = await probe_ats_for_company(client, name, slug=slug, hq_city=city)
                    if entry:
                        return entry
                    return await probe_domain_career_url(client, name, f"https://{slug}.com", hq_city=city)

            found = await asyncio.gather(*[_probe_candidate(x) for x in slice_items], return_exceptions=True)
            entries = [e for e in found if isinstance(e, CompanyEntry)]
            added_total += db.upsert_companies(entries, source_discovered="ats_discovery")

        # 2. Discover Indian enterprises & startups from Wikidata SPARQL
        wiki_rows = await discover_companies_from_wikidata(client, offset=wiki_offset, limit=40)
        if wiki_rows:
            db.set_state("wikidata_offset", str(wiki_offset + len(wiki_rows)))
            async def _probe_wiki(item: tuple[str, str, str]) -> CompanyEntry | None:
                name, website, city = item
                if db.company_exists(name):
                    return None
                async with sem:
                    entry = await probe_ats_for_company(client, name, hq_city=city)
                    if entry:
                        return entry
                    return await probe_domain_career_url(client, name, website, hq_city=city)

            wiki_found = await asyncio.gather(*[_probe_wiki(w) for w in wiki_rows], return_exceptions=True)
            wiki_entries = [e for e in wiki_found if isinstance(e, CompanyEntry)]
            added_total += db.upsert_companies(wiki_entries, source_discovered="wikidata_india")

    msg = f"Discovery pass added {added_total} new companies with verified career URLs."
    return added_total, msg
