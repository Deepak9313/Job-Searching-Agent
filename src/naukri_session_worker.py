from __future__ import annotations

import asyncio
from pathlib import Path
import re
from typing import Optional
from urllib.parse import quote

from bs4 import BeautifulSoup

from src.crawlers.base import (
    MAX_JOB_AGE_DAYS,
    is_job_within_max_age,
    parse_experience_range,
    parse_posted_datetime,
    strip_html,
)
from src.database import JobDatabase
from src.hr_database import HRDatabase
from src.hr_extractor import extract_hr_contacts
from src.india_geo import is_india_job
from src.models import JobListing, SearchCriteria
from src.portal_session_base import (
    BASE_DIR,
    DEFAULT_OUTPUT_DIR,
    PortalSessionWorker,
    chunk_keywords_pairs,
    collect_search_keywords,
    has_desktop_display,
    parse_cookie_input as _base_parse_cookie_input,
)

NAUKRI_PROFILE_DIR = BASE_DIR / "data" / "naukri_browser_profile"


def _has_desktop_display() -> bool:
    return has_desktop_display()


def parse_cookie_input(raw: str) -> list[dict]:
    """Parse JSON cookie export or raw 'k=v; k2=v2' header into Playwright cookies for .naukri.com."""
    return _base_parse_cookie_input(raw, default_domain=".naukri.com")


def _naukri_slug(text: str) -> str:
    return "-".join(part for part in re.sub(r"[^a-zA-Z0-9\s]", " ", text.lower()).split() if part)


def _normalize_naukri_location(loc: str) -> str:
    clean = (loc or "India").split(",")[0].strip()
    low = clean.lower()
    if low == "remote":
        return "India"
    aliases = {
        "gurgram": "gurugram",
        "gurgoan": "gurugram",
        "banglore": "bengaluru",
        "bangalore": "bengaluru",
        "hyd": "hyderabad",
        "del": "delhi",
    }
    return aliases.get(low, clean)


def build_naukri_search_url(keywords: str, location: str, experience_years: int) -> str:
    """Build Naukri search URL matching jobsearchDeskGNB format."""
    kw_clean = " ".join(keywords.split()).strip() or "software developer"
    loc_clean = _normalize_naukri_location(location)
    slug_kw = _naukri_slug(kw_clean)
    slug_loc = _naukri_slug(loc_clean)
    return (
        f"https://www.naukri.com/{slug_kw}-jobs-in-{slug_loc}"
        f"?k={quote(kw_clean)}&l={quote(loc_clean)}&experience={max(0, int(experience_years))}"
        f"&nignbevent_src=jobsearchDeskGNB"
    )


def parse_naukri_dom_html(html: str) -> list[JobListing]:
    """Parse rendered Naukri search results HTML into normalized JobListing objects."""
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select("div.srp-jobtuple-wrapper, article.jobTuple, div.cust-job-tuple")
    jobs: list[JobListing] = []
    seen_links: set[str] = set()

    for card in cards:
        title_el = card.select_one("a.title, a.jobTitle, h2 a")
        if not title_el:
            continue
        title = title_el.get_text(" ", strip=True)
        href = (title_el.get("href") or "").strip()
        if not title or not href:
            continue
        if href.startswith("/"):
            href = f"https://www.naukri.com{href}"
        if href in seen_links:
            continue
        seen_links.add(href)

        comp_el = card.select_one("a.comp-name, a.subTitle, span.comp-name")
        company = comp_el.get_text(" ", strip=True) if comp_el else "Naukri Employer"

        exp_el = card.select_one("span.expwdth, li.experience span, span.exp")
        exp_text = exp_el.get_text(" ", strip=True) if exp_el else ""

        loc_el = card.select_one("span.locWdth, li.location span, span.loc")
        loc_text = loc_el.get_text(" ", strip=True) if loc_el else "India"

        sal_el = card.select_one("span.sal-wrap, li.salary span")
        sal_text = sal_el.get_text(" ", strip=True) if sal_el else ""

        desc_el = card.select_one("span.job-desc, div.job-description")
        desc_text = strip_html(desc_el.get_text(" ", strip=True) if desc_el else "", max_len=900)

        tag_els = card.select("ul.tags-gt li, li.tag-li, span.tag-li")
        tags = [t.get_text(" ", strip=True) for t in tag_els if t.get_text(strip=True)]
        if tags:
            tag_line = f"Key Skills: {', '.join(tags[:12])}"
            desc_text = f"{desc_text} | {tag_line}" if desc_text else tag_line

        date_el = card.select_one("span.job-post-day, span.fleft.postedDate")
        posted_raw = date_el.get_text(" ", strip=True) if date_el else ""
        posted_at = parse_posted_datetime(posted_raw)
        if not is_job_within_max_age(posted_at, max_age_days=MAX_JOB_AGE_DAYS):
            continue
        min_e, max_e, parsed_exp = parse_experience_range(exp_text or desc_text)

        if not is_india_job(loc_text, desc_text, source_is_india_board=True):
            continue

        hr_info = extract_hr_contacts(desc_text)
        jobs.append(
            JobListing(
                title=title,
                designation=title,
                company=company,
                apply_link=href,
                source="Naukri.com (Authenticated)",
                location=loc_text or "India",
                description=desc_text or f"{title} at {company} ({loc_text})",
                experience_text=exp_text or parsed_exp,
                min_exp=min_e,
                max_exp=max_e,
                posted_at=posted_at,
                posted_raw=posted_raw,
                salary=sal_text,
                skills_found=tags,
                hr_contact=str(hr_info["contact_summary"]),
            )
        )
    return jobs


class NaukriSessionWorker(PortalSessionWorker):
    """Manages user-authenticated Naukri browser session and continuous stop-controlled search."""

    PORTAL_NAME = "Naukri.com"
    HEADLESS_ENV_VAR = "NAUKRI_HEADLESS"
    COOKIE_DOMAIN = ".naukri.com"
    FILE_PREFIX = "naukri_jobs"
    LATEST_FILENAME = "latest_naukri_jobs.xlsx"
    SOURCE_LABEL = "Naukri.com (Authenticated Browser)"

    def __init__(
        self,
        db: JobDatabase,
        output_dir: str | Path = DEFAULT_OUTPUT_DIR,
        hr_db: HRDatabase | None = None,
    ) -> None:
        super().__init__(db=db, profile_dir=NAUKRI_PROFILE_DIR, output_dir=output_dir, hr_db=hr_db)

    async def _inspect_login_state(self, page) -> tuple[bool, str]:
        """Check whether the Naukri page shows an authenticated user session."""
        current_url = (page.url or "").lower()
        title = (await page.title()) or ""
        body_text = (await page.inner_text("body"))[:2500] if await page.locator("body").count() else ""
        body_low = body_text.lower()

        is_login_redirect = "nlogin" in current_url or "login" in title.lower()
        has_profile_markers = any(
            marker in body_low
            for marker in ("my naukri", "profile", "recommended jobs", "complete profile", "search jobs")
        ) and not is_login_redirect

        if not has_profile_markers:
            return False, ""

        name_guess = ""
        for sel in ("div.info__heading", "div.user-name", "span.fullname"):
            try:
                if await page.locator(sel).count() > 0:
                    name_guess = (await page.locator(sel).first.inner_text()).strip()
                    if name_guess:
                        break
            except Exception:
                continue
        return True, name_guess or "Verified Naukri Account"

    async def open_login_window(self) -> dict:
        """Open a visible browser window at Naukri login on desktop systems."""
        if not has_desktop_display():
            self.last_error = "No desktop display on this server. Use Headless Login or Import Cookies instead."
            self.activity = self.last_error
            return self.status_snapshot()
        async with self._login_lock:
            self.headless_mode = False
            _ctx, page = await self._get_page(headless=False)
            await page.goto("https://www.naukri.com/nlogin/login", wait_until="domcontentloaded", timeout=30000)
            await page.bring_to_front()
            self.login_window_open = True
            self.last_error = ""
            self.activity = "Naukri browser window opened. Sign in manually, then click 'Test Account Access'."
            return self.status_snapshot()

    async def request_mobile_otp(self, mobile: str) -> dict:
        """Start headless Naukri login with mobile number and trigger OTP."""
        digits = self.normalize_mobile_number(mobile)
        if not digits:
            self.last_error = "Enter a valid 10-digit Indian mobile number (starting with 6-9)."
            self.activity = self.last_error
            return self.status_snapshot()

        async with self._login_lock:
            self.headless_mode = True
            self.otp_required = False
            self.last_error = ""
            self.activity = f"Opening Naukri login headlessly to send OTP to +91 {digits}..."
            try:
                _ctx, page = await self._get_page(headless=True)
                await page.goto("https://www.naukri.com/nlogin/login", wait_until="domcontentloaded", timeout=30000)
                await asyncio.sleep(1.5)

                ok, name_guess = await self._inspect_login_state(page)
                if ok:
                    self.account_accessible = True
                    self.account_name = name_guess
                    self.activity = f"Headless Naukri session active ({self.account_name})."
                    return self.status_snapshot()

                for otp_toggle in (
                    "button:has-text('Use OTP to Login')",
                    "a:has-text('Use OTP to Login')",
                    "span:has-text('Use OTP to Login')",
                    "div:has-text('Use OTP to Login')",
                    "button:has-text('Login using OTP')",
                    "a:has-text('Login using OTP')",
                ):
                    loc = page.locator(otp_toggle).first
                    try:
                        if await loc.count() > 0 and await loc.is_visible():
                            await loc.click()
                            await asyncio.sleep(0.8)
                            break
                    except Exception:
                        continue

                mob_ok = await self._fill_first_visible(
                    page,
                    [
                        "input[placeholder*='mobile' i]",
                        "input[name*='mobile' i]",
                        "input[id*='mobile' i]",
                        "input[type='tel']",
                        "input[maxlength='10']",
                        "form input[type='text']",
                    ],
                    digits,
                )
                if not mob_ok:
                    self.account_accessible = False
                    self.last_error = "Could not locate Naukri mobile number input (possible page block or layout change)."
                    self.activity = self.last_error
                    return self.status_snapshot()

                clicked = False
                for btn_sel in (
                    "button:has-text('Get OTP')",
                    "button:has-text('Send OTP')",
                    "button:has-text('Request OTP')",
                    "button.blue-btn",
                    "button[type='submit']",
                ):
                    btn = page.locator(btn_sel).first
                    try:
                        if await btn.count() > 0 and await btn.is_visible():
                            await btn.click()
                            clicked = True
                            break
                    except Exception:
                        continue
                if not clicked:
                    await page.keyboard.press("Enter")

                await asyncio.sleep(2.8)
                ok, name_guess = await self._inspect_login_state(page)
                if ok:
                    self.account_accessible = True
                    self.account_name = name_guess
                    self.otp_required = False
                    self.activity = f"Headless login succeeded ({self.account_name})."
                    return self.status_snapshot()

                body_low = ((await page.inner_text("body"))[:2500] if await page.locator("body").count() else "").lower()
                has_captcha = any(
                    tok in body_low for tok in ("captcha", "verify you are human", "robot", "access denied")
                ) or (await page.locator("iframe[src*='captcha' i], iframe[src*='recaptcha' i]").count() > 0)
                if has_captcha:
                    self.account_accessible = False
                    self.last_error = (
                        "Naukri requested CAPTCHA/human verification from this server. "
                        "Log in on your browser and paste cookies into 'Import Cookies'."
                    )
                    self.activity = self.last_error
                    return self.status_snapshot()

                err_msg = ""
                for err_sel in ("div.err-msg", "span.err-msg", "div[class*='error' i]", "span[class*='error' i]"):
                    try:
                        loc = page.locator(err_sel).first
                        if await loc.count() > 0 and await loc.is_visible():
                            err_msg = (await loc.inner_text()).strip()
                            if err_msg:
                                break
                    except Exception:
                        continue

                otp_visible = (
                    await page.locator(
                        "input[placeholder*='OTP' i], input[name*='otp' i], input[maxlength='1'], input[maxlength='6'], input[type='tel']"
                    ).count()
                    > 0
                )
                if not err_msg and (otp_visible or any(t in body_low for t in ("otp sent", "enter otp", "resend otp", "verify"))):
                    self.account_accessible = False
                    self.otp_required = True
                    self.activity = f"OTP requested for +91 {digits}. Enter the OTP below and click 'Verify OTP'."
                    return self.status_snapshot()

                self.account_accessible = False
                self.last_error = err_msg or "Could not trigger Naukri OTP. Try 'Import Cookies' instead."
                self.activity = self.last_error
            except Exception as exc:
                self.account_accessible = False
                self.last_error = str(exc)
                self.activity = f"Naukri OTP request failed: {exc}"
            return self.status_snapshot()

    async def submit_otp(self, otp: str) -> dict:
        """Submit mobile OTP in the active headless Naukri login page."""
        return await self._submit_otp_common(
            otp=otp,
            split_selector="input[maxlength='1']",
            single_selectors=[
                "input[placeholder*='OTP' i]",
                "input[name*='otp' i]",
                "input[maxlength='6']",
                "input[maxlength='4']",
                "input[type='tel']",
                "input[type='text']",
            ],
            verify_selectors=(
                "button:has-text('Verify')",
                "button:has-text('Submit')",
                "button:has-text('Login')",
                "button[type='submit']",
            ),
            error_selectors=("div.err-msg", "span.err-msg", "div[class*='error' i]", "span[class*='error' i]"),
        )

    async def test_account_access(self, headless: Optional[bool] = None) -> dict:
        """Verify whether the Naukri session is logged in and job search is accessible."""
        use_headless = self.headless_mode if headless is None else headless
        async with self._login_lock:
            self.activity = "Testing Naukri account accessibility..."
            try:
                _ctx, page = await self._get_page(headless=use_headless)
                await page.goto("https://www.naukri.com/mnjuser/homepage", wait_until="domcontentloaded", timeout=30000)
                await asyncio.sleep(2.0)

                ok, name_guess = await self._inspect_login_state(page)
                if ok:
                    self.account_accessible = True
                    self.account_name = name_guess
                    self.otp_required = False
                    self.last_error = ""
                    self.activity = f"Account accessible ({self.account_name}). Ready to start Naukri background search."
                else:
                    self.account_accessible = False
                    self.account_name = ""
                    self.activity = "Not logged in yet. Sign in headlessly (or import cookies), then re-test."
            except Exception as exc:
                self.account_accessible = False
                self.last_error = str(exc)
                self.activity = f"Naukri access check failed: {exc}"
            return self.status_snapshot()

    def export_naukri_excel(self, criteria: SearchCriteria) -> str:
        """Create separate naukri_jobs_<timestamp>.xlsx with Matched + Unmatched/Unfiltered sheets."""
        return self.export_portal_excel(criteria)

    async def _select_experience_ui(self, page, exp_int: int) -> None:
        exp_selectors = [
            "input#experienceDD",
            "input[placeholder*='experience' i]",
            "div.nI-gNb-sb__exp input",
        ]
        clicked = False
        for sel in exp_selectors:
            loc = page.locator(sel).first
            try:
                if await loc.count() > 0 and await loc.is_visible():
                    await loc.click()
                    clicked = True
                    break
            except Exception:
                continue
        if not clicked:
            return

        await asyncio.sleep(0.35)
        target_labels = ["Fresher"] if exp_int <= 0 else [f"{exp_int} years", f"{exp_int} year", str(exp_int)]
        for label in target_labels:
            for opt_sel in (
                f"ul.dropdown li:has-text('{label}')",
                f"div.dropdown li:has-text('{label}')",
                f"li span:text-is('{label}')",
            ):
                opt = page.locator(opt_sel).first
                try:
                    if await opt.count() > 0 and await opt.is_visible():
                        await opt.click()
                        return
                except Exception:
                    continue

    async def _submit_search_via_ui(self, page, kw_query: str, loc_clean: str, exp_int: int) -> bool:
        """Open Naukri homepage, type keywords/location/experience into the search box, and click Search."""
        self.activity = f"Opening Naukri search box for '{kw_query}' in '{loc_clean}' ({exp_int} yrs)..."
        await page.goto("https://www.naukri.com/mnjuser/homepage", wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(1.2)

        for expand_sel in (
            "span.nI-gNb-sb__placeholder",
            "div.nI-gNb-sb__main",
            "button:has-text('Search jobs here')",
        ):
            el = page.locator(expand_sel).first
            try:
                if await el.count() > 0 and await el.is_visible():
                    await el.click()
                    await asyncio.sleep(0.5)
                    break
            except Exception:
                continue

        kw_ok = await self._fill_first_visible(
            page,
            [
                "input.suggestor-input[placeholder*='keyword' i]",
                "input.suggestor-input[placeholder*='skill' i]",
                "input.suggestor-input[placeholder*='designation' i]",
                "div.nI-gNb-sb__keywords input.suggestor-input",
                "input[placeholder*='Enter keyword' i]",
            ],
            kw_query,
        )
        await page.keyboard.press("Escape")
        await asyncio.sleep(0.25)

        await self._select_experience_ui(page, exp_int)
        await asyncio.sleep(0.25)

        loc_ok = await self._fill_first_visible(
            page,
            [
                "input.suggestor-input[placeholder*='location' i]",
                "div.nI-gNb-sb__locations input.suggestor-input",
                "input[placeholder*='Enter location' i]",
            ],
            loc_clean,
        )
        await asyncio.sleep(0.45)
        loc_sugg = page.locator("div.nI-gNb-sb__locations ul.Sdrop li, div.suggestor-wrapper ul li").first
        try:
            if loc_ok and await loc_sugg.count() > 0 and await loc_sugg.is_visible():
                await loc_sugg.click()
            else:
                await page.keyboard.press("Escape")
        except Exception:
            await page.keyboard.press("Escape")

        if not kw_ok:
            return False

        for btn_sel in (
            "button.nI-gNb-sb__icon-wrapper",
            "div.qsbSubmit",
            "button:has-text('Search')",
        ):
            btn = page.locator(btn_sel).first
            try:
                if await btn.count() > 0 and await btn.is_visible():
                    await btn.click()
                    await asyncio.sleep(2.0)
                    return True
            except Exception:
                continue

        await page.keyboard.press("Enter")
        await asyncio.sleep(2.0)
        return True

    async def _try_sort_by_date_ui(self, page) -> None:
        """Attempt to switch Naukri sort dropdown to Date (freshest first) via UI."""
        for sort_sel in ("button#filter-sort", "div[class*='sort'] button", "span:has-text('Relevance')"):
            el = page.locator(sort_sel).first
            try:
                if await el.count() > 0 and await el.is_visible():
                    await el.click()
                    await asyncio.sleep(0.35)
                    date_opt = page.locator("li:has-text('Date'), a:has-text('Date'), span:text-is('Date')").first
                    if await date_opt.count() > 0 and await date_opt.is_visible():
                        await date_opt.click()
                        await asyncio.sleep(1.5)
                    return
            except Exception:
                continue

    async def _click_next_page(self, page) -> bool:
        """Paginate via the actual Next button on Naukri results."""
        for next_sel in (
            "a:has-text('Next')",
            "a.styles_btn-secondary__2AsIP:has-text('Next')",
            "button:has-text('Next')",
        ):
            btn = page.locator(next_sel).last
            try:
                if await btn.count() > 0 and await btn.is_visible():
                    disabled = await btn.get_attribute("disabled")
                    cls = (await btn.get_attribute("class")) or ""
                    if disabled is not None or "disabled" in cls.lower():
                        return False
                    await btn.click()
                    await asyncio.sleep(2.0)
                    return True
            except Exception:
                continue
        return False

    async def _enrich_jobs_hr_contacts(self, ctx, jobs: list[JobListing], max_fetch: int = 8) -> None:
        """Fetch Naukri detail pages for top cards to extract HR email/phone from full job descriptions."""
        fetched = 0
        for job in jobs:
            if self._stop_event.is_set() or fetched >= max_fetch:
                break
            if job.hr_contact or "naukri.com" not in (job.apply_link or "").lower():
                continue
            fetched += 1
            try:
                resp = await ctx.request.get(job.apply_link, timeout=9000)
                if resp.status != 200:
                    continue
                body = await resp.text()
                plain = strip_html(body, max_len=6000)
                info = extract_hr_contacts(plain)
                if info["has_contact"]:
                    job.hr_contact = str(info["contact_summary"])
                    if plain and len(plain) > len(job.description):
                        job.description = plain[:900]
            except Exception:
                continue

    async def _run_naukri_worker(
        self,
        worker_idx: int,
        total_workers: int,
        kw_query: str,
        ctx,
        sem: asyncio.Semaphore,
        criteria: SearchCriteria,
        loc_clean: str,
        exp_int: int,
    ) -> None:
        """Run one Naukri search worker for a 2-keyword comma-separated chunk and merge into one Excel."""
        async with sem:
            if self._stop_event.is_set():
                return
            page = await ctx.new_page()
            try:
                submitted = await self._submit_search_via_ui(page, kw_query, loc_clean, exp_int)
                if not submitted or "jobs-in-" not in page.url.lower():
                    fallback_url = build_naukri_search_url(kw_query, loc_clean, exp_int)
                    self.activity = f"[Worker {worker_idx}/{total_workers}] Navigating to Naukri results for '{kw_query}'..."
                    await page.goto(fallback_url, wait_until="domcontentloaded", timeout=30000)

                body_peek = (await page.inner_text("body"))[:600] if await page.locator("body").count() else ""
                if "something went wrong" in body_peek.lower():
                    reload_btn = page.locator("button:has-text('Reload')").first
                    if await reload_btn.count() > 0:
                        await reload_btn.click()
                        await asyncio.sleep(2.0)
                    else:
                        await page.goto(
                            build_naukri_search_url(kw_query, loc_clean, exp_int),
                            wait_until="domcontentloaded",
                            timeout=30000,
                        )

                await self._try_sort_by_date_ui(page)

                page_no = 1
                while not self._stop_event.is_set() and page_no <= 15:
                    self.activity = (
                        f"[Worker {worker_idx}/{total_workers}] '{kw_query}' p.{page_no} "
                        f"({len(self.raw_collected)} unique jobs)..."
                    )
                    try:
                        await page.wait_for_selector(
                            "div.srp-jobtuple-wrapper, article.jobTuple, div.cust-job-tuple",
                            timeout=8000,
                        )
                    except Exception:
                        pass

                    html = await page.content()
                    found = parse_naukri_dom_html(html)
                    self.pages_scanned += 1

                    if found:
                        await self._enrich_jobs_hr_contacts(ctx, found, max_fetch=8)
                        async with self._export_lock:
                            for job in found:
                                self.raw_collected[job.apply_link] = job
                            self._persist_categorized(found, criteria)
                            self.export_naukri_excel(criteria)
                            self.activity = (
                                f"[W{worker_idx}/{total_workers}] '{kw_query}' p.{page_no}: +{len(found)} jobs | "
                                f"Single Excel Total: {len(self.raw_collected)} "
                                f"({self.matched_count} matched, {self.unmatched_count} unmatched)"
                            )
                        page_no += 1
                        if not await self._click_next_page(page):
                            break
                    else:
                        break

                    for _ in range(5):
                        if self._stop_event.is_set():
                            break
                        await asyncio.sleep(0.5)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = f"Worker {worker_idx} ({kw_query}): {exc}"
            finally:
                try:
                    if not page.is_closed():
                        await page.close()
                except Exception:
                    pass

    async def _search_loop(self, criteria: SearchCriteria) -> None:
        all_kws = collect_search_keywords(criteria.keywords, criteria.resume_skills)
        # Split into 2-keyword comma-separated chunks; each worker handles one 2-keyword chunk
        keyword_chunks = chunk_keywords_pairs(all_kws, pair_size=2)
        loc_clean = _normalize_naukri_location(criteria.location)
        exp_int = max(0, int(round(criteria.experience_years)))

        try:
            ctx, _seed_page = await self._get_page(headless=self.headless_mode)
            max_concurrent = min(len(keyword_chunks), 3)

            while not self._stop_event.is_set():
                if getattr(_seed_page, "is_closed", lambda: True)():
                    ctx, _seed_page = await self._get_page(headless=self.headless_mode)

                sem = asyncio.Semaphore(max(1, max_concurrent))
                self.activity = (
                    f"Running {len(keyword_chunks)} Naukri worker(s) (2 comma-separated keywords each) "
                    f"into single Excel..."
                )
                worker_tasks = [
                    asyncio.create_task(
                        self._run_naukri_worker(
                            idx,
                            len(keyword_chunks),
                            kw_chunk,
                            ctx,
                            sem,
                            criteria,
                            loc_clean,
                            exp_int,
                        )
                    )
                    for idx, kw_chunk in enumerate(keyword_chunks, start=1)
                ]
                await asyncio.gather(*worker_tasks, return_exceptions=True)

                self.cycles_completed += 1
                self.activity = (
                    f"Completed cycle {self.cycles_completed} across {len(keyword_chunks)} 2-keyword worker(s) "
                    f"({len(self.raw_collected)} jobs in single Excel). Waiting before next cycle..."
                )
                for _ in range(10):
                    if self._stop_event.is_set():
                        break
                    await asyncio.sleep(0.5)

        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_error = str(exc)
            self.search_state = "error"
            self.activity = f"Naukri search stopped with error: {exc}"
        finally:
            if self.raw_collected:
                async with self._export_lock:
                    self.export_naukri_excel(criteria)
