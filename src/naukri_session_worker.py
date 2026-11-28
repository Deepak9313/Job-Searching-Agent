from __future__ import annotations

import asyncio
from datetime import datetime, timezone
<<<<<<< HEAD
=======
import json
import os
>>>>>>> main
from pathlib import Path
import re
from typing import Optional
from urllib.parse import quote

from bs4 import BeautifulSoup

<<<<<<< HEAD
from src.crawlers.base import parse_experience_range, parse_posted_datetime, strip_html
from src.database import JobDatabase
from src.excel_exporter import export_jobs_to_excel
from src.filter_and_rank import partition_and_rank_jobs
=======
from src.crawlers.base import (
    DEFAULT_HEADERS,
    MAX_JOB_AGE_DAYS,
    is_job_within_max_age,
    parse_experience_range,
    parse_posted_datetime,
    strip_html,
)
from src.database import JobDatabase
from src.excel_exporter import export_jobs_to_excel
from src.filter_and_rank import partition_and_rank_jobs
from src.hr_database import HRDatabase
from src.hr_extractor import extract_hr_contacts
>>>>>>> main
from src.india_geo import is_india_job
from src.models import JobListing, SearchCriteria, SourceStatus

BASE_DIR = Path(__file__).resolve().parent.parent
NAUKRI_PROFILE_DIR = BASE_DIR / "data" / "naukri_browser_profile"
DEFAULT_OUTPUT_DIR = BASE_DIR / "output"


<<<<<<< HEAD
=======
def _has_desktop_display() -> bool:
    if os.name == "nt":
        return True
    return bool(os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY"))


def parse_cookie_input(raw: str) -> list[dict]:
    """Parse JSON cookie export or raw 'k=v; k2=v2' header into Playwright cookies for .naukri.com."""
    text = (raw or "").strip()
    if not text:
        return []
    cookies: list[dict] = []
    if text.startswith("[") or text.startswith("{"):
        parsed = json.loads(text)
        items = parsed if isinstance(parsed, list) else parsed.get("cookies", [])
        for c in items:
            if not isinstance(c, dict):
                continue
            name = str(c.get("name") or "").strip()
            value = str(c.get("value") or "")
            if not name:
                continue
            cookie: dict = {
                "name": name,
                "value": value,
                "domain": str(c.get("domain") or ".naukri.com"),
                "path": str(c.get("path") or "/"),
            }
            if c.get("secure") is not None:
                cookie["secure"] = bool(c.get("secure"))
            if c.get("httpOnly") is not None:
                cookie["httpOnly"] = bool(c.get("httpOnly"))
            same_site = str(c.get("sameSite") or "").capitalize()
            if same_site in {"Strict", "Lax", "None"}:
                cookie["sameSite"] = same_site
            cookies.append(cookie)
        return cookies

    cleaned = text[len("Cookie:") :].strip() if text.lower().startswith("cookie:") else text
    for part in cleaned.split(";"):
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        if not name:
            continue
        cookies.append(
            {
                "name": name,
                "value": value.strip(),
                "domain": ".naukri.com",
                "path": "/",
                "secure": True,
            }
        )
    return cookies


>>>>>>> main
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
<<<<<<< HEAD
=======
        if not is_job_within_max_age(posted_at, max_age_days=MAX_JOB_AGE_DAYS):
            continue
>>>>>>> main
        min_e, max_e, parsed_exp = parse_experience_range(exp_text or desc_text)

        if not is_india_job(loc_text, desc_text, source_is_india_board=True):
            continue

<<<<<<< HEAD
=======
        hr_info = extract_hr_contacts(desc_text)
>>>>>>> main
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
<<<<<<< HEAD
=======
                hr_contact=str(hr_info["contact_summary"]),
>>>>>>> main
            )
        )
    return jobs


class NaukriSessionWorker:
    """Manages user-authenticated Naukri browser session and continuous stop-controlled search."""

<<<<<<< HEAD
    def __init__(self, db: JobDatabase, output_dir: str | Path = DEFAULT_OUTPUT_DIR) -> None:
        self.db = db
=======
    def __init__(
        self,
        db: JobDatabase,
        output_dir: str | Path = DEFAULT_OUTPUT_DIR,
        hr_db: HRDatabase | None = None,
    ) -> None:
        self.db = db
        self.hr_db = hr_db or HRDatabase(db.db_path.parent / "hr_contacts.db")
>>>>>>> main
        self.output_dir = Path(output_dir)
        NAUKRI_PROFILE_DIR.mkdir(parents=True, exist_ok=True)

        self._pw = None
        self._context = None
<<<<<<< HEAD
=======
        self._context_headless: Optional[bool] = None
>>>>>>> main
        self._login_lock = asyncio.Lock()

        self._task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()

<<<<<<< HEAD
        self.login_window_open: bool = False
        self.account_accessible: bool = False
        self.account_name: str = ""
        self.search_state: str = "idle"  # idle | running | stopping | completed | error
        self.activity: str = "Step 1: Click 'Open Naukri Login' to sign in to your Naukri account."
=======
        self.headless_mode: bool = self._default_headless()
        self.login_window_open: bool = False
        self.otp_required: bool = False
        self.account_accessible: bool = False
        self.account_name: str = ""
        self.search_state: str = "idle"  # idle | running | stopping | completed | error
        self.activity: str = (
            "Step 1: Enter Mobile Number & Send OTP (headless) or Import Cookies / Open Desktop Login, then Start Search."
        )
>>>>>>> main
        self.pages_scanned: int = 0
        self.cycles_completed: int = 0
        self.raw_collected: dict[str, JobListing] = {}
        self.matched_count: int = 0
        self.unmatched_count: int = 0
        self.last_excel_path: str = ""
        self.last_error: str = ""
        self._session_filename: Optional[str] = None

<<<<<<< HEAD
    async def _ensure_context(self, headless: bool = False):
        """Reuse or launch a persistent Chromium/Chrome/Edge browser context."""
        from playwright.async_api import async_playwright

        # Check if existing context is alive
        if self._context is not None:
            try:
                _ = self._context.pages
                return self._context
            except Exception:
                await self._close_context()

        self._pw = await async_playwright().start()
        launch_args = ["--disable-blink-features=AutomationControlled"]
=======
    @staticmethod
    def _default_headless() -> bool:
        env_val = os.getenv("NAUKRI_HEADLESS", "").strip().lower()
        if env_val in {"1", "true", "yes", "on"}:
            return True
        if env_val in {"0", "false", "no", "off"}:
            return False
        return not _has_desktop_display()

    def _mark_context_closed(self) -> None:
        self._context = None
        self._context_headless = None
        self.login_window_open = False

    async def _ensure_context(self, headless: Optional[bool] = None):
        """Reuse or launch a persistent Chromium/Chrome/Edge browser context."""
        from playwright.async_api import async_playwright

        use_headless = self.headless_mode if headless is None else headless

        # Check if existing context & underlying browser are still alive with matching headless mode
        if self._context is not None:
            try:
                browser = getattr(self._context, "browser", None)
                is_alive = browser is None or browser.is_connected()
                if is_alive and self._context_headless == use_headless:
                    return self._context
            except Exception:
                pass
            await self._close_context()

        if self._pw is None:
            self._pw = await async_playwright().start()
        launch_args = [
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-dev-shm-usage",
        ]
>>>>>>> main
        last_exc = None
        for channel in ("chrome", "msedge", None):
            try:
                kwargs = {
                    "user_data_dir": str(NAUKRI_PROFILE_DIR),
<<<<<<< HEAD
                    "headless": headless,
                    "args": launch_args,
                    "viewport": {"width": 1280, "height": 840},
=======
                    "headless": use_headless,
                    "args": launch_args,
                    "viewport": {"width": 1280, "height": 840},
                    "user_agent": DEFAULT_HEADERS["User-Agent"],
                    "locale": "en-IN",
>>>>>>> main
                }
                if channel:
                    kwargs["channel"] = channel
                self._context = await self._pw.chromium.launch_persistent_context(**kwargs)
<<<<<<< HEAD
=======
                self._context_headless = use_headless
                try:
                    self._context.on("close", lambda _c: self._mark_context_closed())
                except Exception:
                    pass
>>>>>>> main
                return self._context
            except Exception as exc:
                last_exc = exc
                continue
<<<<<<< HEAD
        raise RuntimeError(f"Could not launch Chrome/Edge browser for Naukri session: {last_exc}")
=======
        raise RuntimeError(f"Could not launch Chromium/Chrome/Edge for Naukri session: {last_exc}")

    async def _get_page(self, headless: Optional[bool] = None):
        """Return an open (ctx, page), automatically reopening the browser if the user closed it."""
        ctx = await self._ensure_context(headless=headless)
        try:
            for p in list(ctx.pages):
                if not p.is_closed():
                    return ctx, p
            return ctx, await ctx.new_page()
        except Exception:
            await self._close_context()
            ctx = await self._ensure_context(headless=headless)
            for p in list(ctx.pages):
                if not p.is_closed():
                    return ctx, p
            return ctx, await ctx.new_page()
>>>>>>> main

    async def _close_context(self) -> None:
        if self._context is not None:
            try:
                await self._context.close()
            except Exception:
                pass
            self._context = None
<<<<<<< HEAD
=======
        self._context_headless = None
>>>>>>> main
        if self._pw is not None:
            try:
                await self._pw.stop()
            except Exception:
                pass
            self._pw = None
        self.login_window_open = False

<<<<<<< HEAD
    async def open_login_window(self) -> dict:
        """Open a visible browser window at Naukri login so the user can sign in manually."""
        async with self._login_lock:
            ctx = await self._ensure_context(headless=False)
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await page.goto("https://www.naukri.com/nlogin/login", wait_until="domcontentloaded", timeout=30000)
            await page.bring_to_front()
            self.login_window_open = True
            self.activity = "Naukri browser window opened. Sign in manually, then click 'Test Naukri Access'."
            return self.status_snapshot()

    async def test_account_access(self) -> dict:
        """Verify whether the Naukri session is logged in and job search is accessible."""
        async with self._login_lock:
            self.activity = "Testing Naukri account accessibility..."
            try:
                ctx = await self._ensure_context(headless=False)
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                await page.goto("https://www.naukri.com/mnjuser/homepage", wait_until="domcontentloaded", timeout=30000)
                await asyncio.sleep(2.0)

                current_url = page.url.lower()
                title = (await page.title()) or ""
                body_text = (await page.inner_text("body"))[:2000] if await page.locator("body").count() else ""

                is_login_redirect = "nlogin" in current_url or "login" in title.lower()
                has_profile_markers = any(
                    marker in body_text.lower()
                    for marker in ("my naukri", "profile", "recommended jobs", "complete profile", "search jobs")
                ) and not is_login_redirect

                if has_profile_markers:
                    # Try reading display name if visible
                    name_guess = ""
                    for sel in ("div.info__heading", "div.user-name", "span.fullname"):
                        if await page.locator(sel).count() > 0:
                            name_guess = (await page.locator(sel).first.inner_text()).strip()
                            if name_guess:
                                break
                    self.account_accessible = True
                    self.account_name = name_guess or "Verified Naukri Account"
=======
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
        if not _has_desktop_display():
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

    @staticmethod
    def normalize_mobile_number(mobile: str) -> str:
        """Normalize an Indian mobile number to 10 digits (e.g. '9876543210'), or '' if invalid."""
        digits = re.sub(r"\D", "", mobile or "")
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        elif len(digits) == 11 and digits.startswith("0"):
            digits = digits[1:]
        if len(digits) == 10 and digits[0] in "6789":
            return digits
        return ""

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

                # Already signed in?
                ok, name_guess = await self._inspect_login_state(page)
                if ok:
                    self.account_accessible = True
                    self.account_name = name_guess
                    self.activity = f"Headless Naukri session active ({self.account_name})."
                    return self.status_snapshot()

                # Switch Naukri login form to Mobile / OTP mode if toggle button is shown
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
        clean_otp = re.sub(r"\s+", "", otp or "")
        if not clean_otp:
            self.last_error = "Enter the OTP code first."
            self.activity = self.last_error
            return self.status_snapshot()

        async with self._login_lock:
            try:
                _ctx, page = await self._get_page(headless=True)

                # Handle split single-digit OTP boxes (e.g., 4 or 6 separate maxlength=1 inputs)
                otp_filled = False
                split_boxes = page.locator("input[maxlength='1']")
                split_count = await split_boxes.count()
                visible_boxes = []
                for idx in range(split_count):
                    box = split_boxes.nth(idx)
                    try:
                        if await box.is_visible():
                            visible_boxes.append(box)
                    except Exception:
                        continue

                if len(visible_boxes) >= len(clean_otp) and len(clean_otp) >= 4:
                    for ch, box in zip(clean_otp, visible_boxes):
                        await box.click()
                        await box.fill(ch)
                    otp_filled = True
                else:
                    otp_filled = await self._fill_first_visible(
                        page,
                        [
                            "input[placeholder*='OTP' i]",
                            "input[name*='otp' i]",
                            "input[maxlength='6']",
                            "input[maxlength='4']",
                            "input[type='tel']",
                            "input[type='text']",
                        ],
                        clean_otp,
                    )

                if not otp_filled:
                    self.last_error = "OTP field not found. Enter your mobile number and click 'Send OTP' first."
                    self.activity = self.last_error
                    return self.status_snapshot()

                clicked = False
                for btn_sel in (
                    "button:has-text('Verify')",
                    "button:has-text('Submit')",
                    "button:has-text('Login')",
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

                await asyncio.sleep(3.0)
                ok, name_guess = await self._inspect_login_state(page)
                if ok:
                    self.account_accessible = True
                    self.account_name = name_guess
                    self.otp_required = False
                    self.last_error = ""
                    self.activity = f"Mobile OTP verified ({self.account_name}). Ready to start Naukri search."
                else:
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
                    self.account_accessible = False
                    self.last_error = err_msg or "OTP verification did not sign in. Check the code or use 'Import Cookies'."
                    self.activity = self.last_error
            except Exception as exc:
                self.last_error = str(exc)
                self.activity = f"OTP submission failed: {exc}"
            return self.status_snapshot()

    async def import_cookies(self, raw_cookies: str) -> dict:
        """Import Naukri session cookies into the persistent headless browser context and verify access."""
        try:
            cookies = parse_cookie_input(raw_cookies)
        except Exception as exc:
            self.last_error = f"Invalid cookie format: {exc}"
            self.activity = self.last_error
            return self.status_snapshot()

        if not cookies:
            self.last_error = "Paste JSON cookies or a 'Cookie:' header string from a logged-in Naukri browser."
            self.activity = self.last_error
            return self.status_snapshot()

        async with self._login_lock:
            self.headless_mode = True
            self.otp_required = False
            self.last_error = ""
            try:
                ctx = await self._ensure_context(headless=True)
                try:
                    await ctx.add_cookies(cookies)
                except Exception:
                    await self._close_context()
                    ctx = await self._ensure_context(headless=True)
                    await ctx.add_cookies(cookies)
            except Exception as exc:
                self.last_error = f"Could not load cookies into browser profile: {exc}"
                self.activity = self.last_error
                return self.status_snapshot()

        return await self.test_account_access(headless=True)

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
>>>>>>> main
                    self.last_error = ""
                    self.activity = f"Account accessible ({self.account_name}). Ready to start Naukri background search."
                else:
                    self.account_accessible = False
                    self.account_name = ""
<<<<<<< HEAD
                    self.activity = "Not logged in yet. Complete login in the Naukri browser window, then re-test."
=======
                    self.activity = "Not logged in yet. Sign in headlessly (or import cookies), then re-test."
>>>>>>> main
            except Exception as exc:
                self.account_accessible = False
                self.last_error = str(exc)
                self.activity = f"Naukri access check failed: {exc}"
            return self.status_snapshot()

    def start_background_search(self, criteria: SearchCriteria) -> dict:
        """Start continuous background Naukri search until Stop is clicked."""
        if self._task and not self._task.done():
            return self.status_snapshot()
        self._stop_event.clear()
        self.search_state = "running"
        self.pages_scanned = 0
        self.cycles_completed = 0
        self.raw_collected = {}
        self.last_error = ""
        self._session_filename = f"naukri_jobs_{datetime.now(timezone.utc).strftime('%Y-%m-%d_%H%M%S')}.xlsx"
        self.activity = "Starting continuous Naukri background search..."
        self._task = asyncio.create_task(self._search_loop(criteria))
        return self.status_snapshot()

    async def stop_and_export(self, criteria: SearchCriteria) -> dict:
        """Stop continuous Naukri search and generate the separate Naukri Excel file."""
        if self._task and not self._task.done():
            self.search_state = "stopping"
            self.activity = "Stopping Naukri background search & generating Naukri Excel..."
            self._stop_event.set()
            try:
                await asyncio.wait_for(self._task, timeout=15.0)
            except asyncio.TimeoutError:
                self._task.cancel()
            except Exception:
                pass
        path = self.export_naukri_excel(criteria)
        self.search_state = "completed"
        self.activity = f"Stopped. Exported separate Naukri Excel: {Path(path).name}"
        return self.status_snapshot()

    def export_naukri_excel(self, criteria: SearchCriteria) -> str:
        """Create separate naukri_jobs_<timestamp>.xlsx with Matched + Unmatched/Unfiltered sheets."""
<<<<<<< HEAD
        raw_list = list(self.raw_collected.values())
=======
        raw_list = [j for j in self.raw_collected.values() if is_job_within_max_age(j.posted_at, MAX_JOB_AGE_DAYS)]
>>>>>>> main
        matched, unmatched = partition_and_rank_jobs(raw_list, criteria)
        self.matched_count = len(matched)
        self.unmatched_count = len(unmatched)

        statuses = [
            SourceStatus(
                source="Naukri.com (Authenticated Browser)",
                fetched_count=len(raw_list),
                matched_count=len(matched),
                status="ok" if raw_list else "partial",
                message=f"Pages scanned: {self.pages_scanned} | Cycles: {self.cycles_completed}",
            )
        ]
        out_path = export_jobs_to_excel(
            jobs=matched,
            criteria=criteria,
            source_statuses=statuses,
            output_dir=self.output_dir,
            total_raw_fetched=len(raw_list),
            unmatched_jobs=unmatched,
            file_prefix="naukri_jobs",
            latest_filename="latest_naukri_jobs.xlsx",
            fixed_filename=self._session_filename,
        )
        self.last_excel_path = str(out_path)
        return self.last_excel_path

    async def _fill_first_visible(self, page, selectors: list[str], value: str) -> bool:
        for sel in selectors:
            loc = page.locator(sel)
            count = await loc.count()
            for idx in range(count):
                item = loc.nth(idx)
                try:
                    if await item.is_visible():
                        await item.click()
                        await item.fill("")
                        await item.type(value, delay=35)
                        return True
                except Exception:
                    continue
        return False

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

        # Expand collapsed search pill in Naukri top navigation bar if present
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

        # 1. Type Keywords into the search input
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

        # 2. Pick Experience from dropdown
        await self._select_experience_ui(page, exp_int)
        await asyncio.sleep(0.25)

        # 3. Type Location into location input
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
        # Click first location suggestion if shown, else dismiss dropdown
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

        # 4. Click Search button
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

<<<<<<< HEAD
=======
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

>>>>>>> main
    async def _search_loop(self, criteria: SearchCriteria) -> None:
        # Build search queries from user's keywords (max 2-3 terms per query so Naukri returns rich results)
        raw_kws = [k.strip() for k in criteria.keywords if k.strip()]
        if not raw_kws:
            queries = ["software developer"]
        elif len(raw_kws) == 1:
            queries = raw_kws
        else:
            # First run pair of top 2 keywords, then individual keywords on subsequent cycles
            queries = [" ".join(raw_kws[:2])] + raw_kws

        loc_clean = _normalize_naukri_location(criteria.location)
        exp_int = max(0, int(round(criteria.experience_years)))

        try:
<<<<<<< HEAD
            ctx = await self._ensure_context(headless=False)
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()

            q_idx = 0
            while not self._stop_event.is_set():
=======
            ctx, page = await self._get_page(headless=self.headless_mode)

            q_idx = 0
            while not self._stop_event.is_set():
                if page.is_closed():
                    ctx, page = await self._get_page(headless=self.headless_mode)
>>>>>>> main
                kw_query = queries[q_idx % len(queries)]
                q_idx += 1

                # Perform search through Naukri's real search box first
<<<<<<< HEAD
                submitted = await self._submit_search_via_ui(page, kw_query, loc_clean, exp_int)
=======
                try:
                    submitted = await self._submit_search_via_ui(page, kw_query, loc_clean, exp_int)
                except Exception as nav_exc:
                    if "closed" in str(nav_exc).lower():
                        await self._close_context()
                        ctx, page = await self._get_page(headless=self.headless_mode)
                        submitted = await self._submit_search_via_ui(page, kw_query, loc_clean, exp_int)
                    else:
                        raise
>>>>>>> main
                if not submitted or "jobs-in-" not in page.url.lower():
                    fallback_url = build_naukri_search_url(kw_query, loc_clean, exp_int)
                    self.activity = f"Navigating to Naukri search results for '{kw_query}' in '{loc_clean}'..."
                    await page.goto(fallback_url, wait_until="domcontentloaded", timeout=30000)

                # If Naukri shows 'Oops! Something went wrong', click Reload or fallback URL
                body_peek = (await page.inner_text("body"))[:600] if await page.locator("body").count() else ""
                if "something went wrong" in body_peek.lower():
                    reload_btn = page.locator("button:has-text('Reload')").first
                    if await reload_btn.count() > 0:
                        await reload_btn.click()
                        await asyncio.sleep(2.0)
                    else:
                        await page.goto(build_naukri_search_url(kw_query, loc_clean, exp_int), wait_until="domcontentloaded", timeout=30000)

                # Try switching sort order to Date via UI
                await self._try_sort_by_date_ui(page)

                page_no = 1
                while not self._stop_event.is_set() and page_no <= 15:
                    self.activity = (
                        f"Naukri '{kw_query}' page {page_no} ({len(self.raw_collected)} unique jobs collected)..."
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
<<<<<<< HEAD
                        for job in found:
                            self.raw_collected[job.apply_link] = job
                        self.db.upsert_jobs(found)
=======
                        await self._enrich_jobs_hr_contacts(ctx, found, max_fetch=8)
                        for job in found:
                            self.raw_collected[job.apply_link] = job
                        self.db.upsert_jobs(found)
                        self.hr_db.upsert_hr_from_jobs(found, search_keywords=criteria.keywords)
>>>>>>> main
                        self.export_naukri_excel(criteria)
                        self.activity = (
                            f"'{kw_query}' p.{page_no}: +{len(found)} jobs | Total: {len(self.raw_collected)} "
                            f"({self.matched_count} matched, {self.unmatched_count} unfiltered)"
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

                self.cycles_completed += 1
                self.activity = (
                    f"Completed cycle for '{kw_query}' ({len(self.raw_collected)} jobs). Moving to next query..."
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
                self.export_naukri_excel(criteria)

    async def shutdown(self) -> None:
        self._stop_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await self._close_context()

    def status_snapshot(self) -> dict:
        return {
<<<<<<< HEAD
            "login_window_open": self.login_window_open,
=======
            "headless_mode": self.headless_mode,
            "desktop_display_available": _has_desktop_display(),
            "login_window_open": self.login_window_open,
            "otp_required": self.otp_required,
>>>>>>> main
            "account_accessible": self.account_accessible,
            "account_name": self.account_name,
            "search_state": self.search_state,
            "activity": self.activity,
            "pages_scanned": self.pages_scanned,
            "cycles_completed": self.cycles_completed,
            "raw_count": len(self.raw_collected),
            "matched_count": self.matched_count,
            "unmatched_count": self.unmatched_count,
<<<<<<< HEAD
=======
            "hr_contacts_count": self.hr_db.get_stats()["total_hr_contacts"],
>>>>>>> main
            "last_excel_path": self.last_excel_path,
            "last_error": self.last_error,
        }
