from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
from typing import Optional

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
from src.models import JobListing, SearchCriteria
from src.portal_session_base import (
    BASE_DIR,
    DEFAULT_OUTPUT_DIR,
    PortalSessionWorker,
    collect_search_keywords,
    has_desktop_display,
    parse_cookie_input as _base_parse_cookie_input,
)

HIRIST_PROFILE_DIR = BASE_DIR / "data" / "hirist_browser_profile"

# Verified against Hirist.tech live location dropdown (`input[name='loc']`)
HIRIST_LOCATION_IDS: dict[str, tuple[str, str]] = {
    "india": ("Anywhere in India", "0"),
    "anywhere in india": ("Anywhere in India", "88"),
    "pan india": ("Anywhere in India", "88"),
    "metros": ("Metros", "87"),
    "remote": ("Remote", "132"),
    "bengaluru": ("Bangalore", "3"),
    "bangalore": ("Bangalore", "3"),
    "banglore": ("Bangalore", "3"),
    "gurugram": ("Gurgaon/Gurugram", "37"),
    "gurgaon": ("Gurgaon/Gurugram", "37"),
    "gurgram": ("Gurgaon/Gurugram", "37"),
    "gurgoan": ("Gurgaon/Gurugram", "37"),
    "delhi ncr": ("Delhi NCR", "1"),
    "ncr": ("Delhi NCR", "1"),
    "delhi": ("Delhi", "36"),
    "new delhi": ("Delhi", "36"),
    "noida": ("Noida", "38"),
    "greater noida": ("Greater Noida", "39"),
    "faridabad": ("Faridabad", "40"),
    "ghaziabad": ("Ghaziabad", "41"),
    "hyderabad": ("Hyderabad", "4"),
    "hyd": ("Hyderabad", "4"),
    "mumbai": ("Mumbai", "2"),
    "navi mumbai": ("Navi Mumbai", "68"),
    "thane": ("Thane", "69"),
    "pune": ("Pune", "7"),
    "chennai": ("Chennai", "6"),
    "kolkata": ("Kolkata", "5"),
    "ahmedabad": ("Ahmedabad", "53"),
    "chandigarh": ("Chandigarh", "14"),
    "jaipur": ("Jaipur", "11"),
    "indore": ("Indore", "130"),
    "kochi": ("Cochin/Kochi", "70"),
    "cochin": ("Cochin/Kochi", "70"),
    "coimbatore": ("Coimbatore", "84"),
    "bhubaneswar": ("Bhubaneshwar", "65"),
    "bhubaneshwar": ("Bhubaneshwar", "65"),
    "nagpur": ("Nagpur", "66"),
    "lucknow": ("Lucknow", "60"),
    "mohali": ("Mohali", "131"),
    "thiruvananthapuram": ("Trivandrum/Thiruvananthapuram", "75"),
    "trivandrum": ("Trivandrum/Thiruvananthapuram", "75"),
    "mysuru": ("Mysore", "73"),
    "mysore": ("Mysore", "73"),
    "vadodara": ("Vadodara/Baroda", "56"),
    "surat": ("Surat", "54"),
}


def parse_hirist_cookie_input(raw: str) -> list[dict]:
    """Parse JSON cookie export or raw 'Cookie:' header into Playwright cookies for .hirist.tech & .hirist.com."""
    text = (raw or "").strip()
    if text.startswith("[") or text.startswith("{"):
        return _base_parse_cookie_input(raw, default_domain=".hirist.tech")
    tech_cookies = _base_parse_cookie_input(raw, default_domain=".hirist.tech")
    com_cookies = _base_parse_cookie_input(raw, default_domain=".hirist.com")
    return tech_cookies + com_cookies


def _hirist_slug(text: str) -> str:
    return "-".join(part for part in re.sub(r"[^a-zA-Z0-9\s]", " ", text.lower()).split() if part)


def _normalize_hirist_location(loc: str) -> tuple[str, str]:
    clean = (loc or "India").split(",")[0].strip()
    low = clean.lower()
    if low in HIRIST_LOCATION_IDS:
        return HIRIST_LOCATION_IDS[low]
    return clean or "Anywhere in India", "0"


def build_hirist_search_url(
    keywords: str,
    location: str = "India",
    experience_years: float | int = 0,
    page_no: int = 1,
) -> str:
    """Build Hirist.tech search URL matching /search/<slug>-jobs?loc=...&minexp=...&maxexp=..."""
    kw_clean = " ".join(keywords.split()).strip() or "software engineer"
    slug_kw = _hirist_slug(kw_clean)
    _loc_label, loc_id = _normalize_hirist_location(location)
    exp_int = max(0, int(round(float(experience_years or 0))))
    min_exp = max(0, exp_int - 2) if exp_int > 1 else 0
    max_exp = min(30, max(2, exp_int + 3))
    base = f"https://www.hirist.tech/search/{slug_kw}-jobs?loc={loc_id}&minexp={min_exp}&maxexp={max_exp}"
    if page_no > 1:
        base += f"&page={page_no}"
    return base


def _infer_company_from_title(title: str) -> str:
    if " - " in title:
        prefix = title.split(" - ", 1)[0].strip()
        generic_prefixes = (
            "senior",
            "junior",
            "lead",
            "staff",
            "principal",
            "python",
            "java",
            "full stack",
            "backend",
            "frontend",
            "software",
            "data",
            "devops",
            "ai",
            "ml",
        )
        if prefix and len(prefix) <= 45 and not prefix.lower().startswith(generic_prefixes):
            return prefix
    return "Hirist Employer"


def parse_hirist_api_payload(payload: dict) -> list[JobListing]:
    """Parse JSON response from gladiator.hirist.tech/job/search into normalized JobListing objects."""
    jobs: list[JobListing] = []
    seen_links: set[str] = set()

    for item in payload.get("data", []) or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue

        href = str(item.get("jobDetailUrl") or "").strip()
        if not href:
            job_id = item.get("id")
            if job_id:
                href = f"https://www.hirist.tech/j/{_hirist_slug(title)}-{job_id}"
        if not href:
            continue
        if href.startswith("/"):
            href = f"https://www.hirist.tech{href}"
        if href in seen_links:
            continue
        seen_links.add(href)

        comp_data = item.get("companyData") or {}
        company = str(comp_data.get("companyName") or comp_data.get("companyNameNotAnalyzed") or "").strip()
        if not company:
            company = _infer_company_from_title(title)

        loc_names = [
            str(loc.get("name") or "").strip()
            for loc in (item.get("locations") or [])
            if isinstance(loc, dict) and str(loc.get("name") or "").strip()
        ]
        if item.get("workFromHome") and not any("remote" in n.lower() for n in loc_names):
            loc_names.append("Remote")
        if loc_names:
            loc_text = ", ".join(loc_names)
        else:
            alias = str(item.get("createdByAlias") or "").strip()
            if alias.lower() == "multiple locations":
                loc_text = "Multiple Locations (India)"
            else:
                loc_text = alias or "India"

        min_e = float(item["min"]) if item.get("min") is not None else None
        max_e = float(item["max"]) if item.get("max") is not None else None
        exp_text = (
            f"{int(min_e)}-{int(max_e)} yrs"
            if min_e is not None and max_e is not None
            else (f"{int(min_e)}+ yrs" if min_e is not None else "")
        )

        tags = [
            str(t.get("name") or "").strip()
            for t in (item.get("tags") or [])
            if isinstance(t, dict) and str(t.get("name") or "").strip()
        ]
        designation = str(item.get("jobdesignation") or title).strip()

        salary = ""
        if not item.get("hideSal") and (item.get("minSal") or item.get("maxSal")):
            lo_s = item.get("minSal") or 0
            hi_s = item.get("maxSal") or lo_s
            salary = f"{lo_s}-{hi_s} LPA"

        posted_raw_val = item.get("createdTimeMs") or item.get("createdTime")
        posted_at = parse_posted_datetime(posted_raw_val)
        if not is_job_within_max_age(posted_at, max_age_days=MAX_JOB_AGE_DAYS):
            continue
        posted_raw = posted_at.strftime("%d %b %Y") if posted_at else ""

        desc_parts = [f"{designation} at {company}"]
        if loc_text:
            desc_parts.append(f"Location: {loc_text}")
        if exp_text:
            desc_parts.append(f"Experience: {exp_text}")
        if tags:
            desc_parts.append(f"Key Skills: {', '.join(tags[:14])}")
        desc_text = " | ".join(desc_parts)

        hr_info = extract_hr_contacts(desc_text)
        jobs.append(
            JobListing(
                title=title,
                designation=designation,
                company=company,
                apply_link=href,
                source="Hirist.tech (Authenticated)",
                location=loc_text,
                description=desc_text,
                experience_text=exp_text,
                min_exp=min_e,
                max_exp=max_e,
                posted_at=posted_at,
                posted_raw=posted_raw,
                salary=salary,
                skills_found=tags,
                is_remote_india=bool(item.get("workFromHome")),
                hr_contact=str(hr_info["contact_summary"]),
            )
        )
    return jobs


def parse_hirist_dom_html(html: str) -> list[JobListing]:
    """Parse rendered Hirist.tech search results HTML into normalized JobListing objects."""
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select("div.joblist-card-v2")
    jobs: list[JobListing] = []
    seen_links: set[str] = set()

    for card in cards:
        link_el = card.select_one("a[href*='/j/']")
        if not link_el:
            continue
        href = (link_el.get("href") or "").strip()
        if not href:
            continue
        if href.startswith("/"):
            href = f"https://www.hirist.tech{href}"
        # Strip tracking query params from canonical link for clean dedup
        clean_href = href.split("?", 1)[0]
        if clean_href in seen_links:
            continue
        seen_links.add(clean_href)

        title_el = card.select_one("[data-testid='job_title']")
        title = ""
        if title_el:
            # Exclude nested save/bookmark button text
            title_clone = BeautifulSoup(str(title_el), "html.parser")
            for icon in title_clone.select(".save-icon"):
                icon.decompose()
            title = title_clone.get_text(" ", strip=True)
        if not title:
            title = link_el.get_text(" ", strip=True).splitlines()[0].strip()
        if not title:
            continue

        comp_el = card.select_one("[data-testid='company_name'], .company-name")
        company = comp_el.get_text(" ", strip=True) if comp_el else _infer_company_from_title(title)

        exp_el = card.select_one("[data-testid='job_experience']")
        exp_text = exp_el.get_text(" ", strip=True) if exp_el else ""
        min_e, max_e, parsed_exp = parse_experience_range(exp_text)

        loc_el = card.select_one("[data-testid='job_location']")
        loc_text = loc_el.get_text(" ", strip=True) if loc_el else "India"
        if loc_text.lower() == "multiple locations":
            loc_text = "Multiple Locations (India)"

        tag_els = card.select("[data-testid^='job_tag_']")
        tags = [t.get_text(" ", strip=True) for t in tag_els if t.get_text(strip=True)]

        date_el = card.select_one("[data-testid='date_posted'], [data-testid='date_posted_mobile']")
        posted_raw = date_el.get_text(" ", strip=True) if date_el else ""
        posted_at = parse_posted_datetime(posted_raw)
        if not is_job_within_max_age(posted_at, max_age_days=MAX_JOB_AGE_DAYS):
            continue

        desc_parts = [f"{title} at {company}"]
        if loc_text:
            desc_parts.append(f"Location: {loc_text}")
        if exp_text or parsed_exp:
            desc_parts.append(f"Experience: {exp_text or parsed_exp}")
        if tags:
            desc_parts.append(f"Key Skills: {', '.join(tags[:12])}")
        desc_text = " | ".join(desc_parts)

        hr_info = extract_hr_contacts(desc_text)
        jobs.append(
            JobListing(
                title=title,
                designation=title,
                company=company,
                apply_link=clean_href,
                source="Hirist.tech (Authenticated)",
                location=loc_text or "India",
                description=desc_text,
                experience_text=exp_text or parsed_exp,
                min_exp=min_e,
                max_exp=max_e,
                posted_at=posted_at,
                posted_raw=posted_raw,
                skills_found=tags,
                hr_contact=str(hr_info["contact_summary"]),
            )
        )
    return jobs


class HiristSessionWorker(PortalSessionWorker):
    """Manages user-authenticated Hirist.tech browser session and continuous stop-controlled search."""

    PORTAL_NAME = "Hirist.tech"
    HEADLESS_ENV_VAR = "HIRIST_HEADLESS"
    COOKIE_DOMAIN = ".hirist.tech"
    FILE_PREFIX = "hirist_jobs"
    LATEST_FILENAME = "latest_hirist_jobs.xlsx"
    SOURCE_LABEL = "Hirist.tech (Authenticated Browser)"

    def __init__(
        self,
        db: JobDatabase,
        output_dir: str | Path = DEFAULT_OUTPUT_DIR,
        hr_db: HRDatabase | None = None,
    ) -> None:
        super().__init__(db=db, profile_dir=HIRIST_PROFILE_DIR, output_dir=output_dir, hr_db=hr_db)

    async def _dismiss_overlays(self, page) -> None:
        for sel in ("button:has-text('Got it')", "button[aria-label='close' i]"):
            try:
                loc = page.locator(sel).first
                if await loc.count() > 0 and await loc.is_visible():
                    await loc.click()
                    await asyncio.sleep(0.3)
            except Exception:
                continue

    async def _has_visible_login_input(self, page) -> bool:
        for sel in (
            "div[role='dialog'] input[name='otpIdentifier']",
            "input[name='otpIdentifier']",
            "div[role='dialog'] input[placeholder*='Email or Mobile' i]",
            "input[placeholder*='Email or Mobile' i]",
            "div[role='dialog'] input[placeholder*='Mobile' i]",
            "div[role='dialog'] input[type='tel']",
            "div[role='dialog'] input[type='text']",
            "div[role='dialog'] input[type='password']",
        ):
            loc = page.locator(sel)
            try:
                count = await loc.count()
                for idx in range(count):
                    if await loc.nth(idx).is_visible():
                        return True
            except Exception:
                continue
        return False

    async def _open_login_dialog(self, page) -> bool:
        """Click the visible Login button on Hirist to open the MUI login modal (handles hydration delays)."""
        if await self._has_visible_login_input(page):
            return True

        try:
            await page.wait_for_selector("button:has-text('Login'), a:has-text('Login')", timeout=10000)
        except Exception:
            pass

        for _attempt in range(3):
            await self._dismiss_overlays(page)
            for sel in (
                "header button:has-text('Login')",
                "button:has-text('Login')",
                "a:has-text('Login')",
                "button:has-text('Login to your account')",
            ):
                btns = page.locator(sel)
                try:
                    count = await btns.count()
                except Exception:
                    count = 0
                for idx in range(count):
                    b = btns.nth(idx)
                    try:
                        if await b.is_visible():
                            txt = (await b.inner_text()).strip().lower()
                            if txt in {"login", "login to your account"}:
                                await b.click()
                                try:
                                    await page.wait_for_selector(
                                        "div[role='dialog'] input, input[name='otpIdentifier']",
                                        timeout=3500,
                                    )
                                except Exception:
                                    await asyncio.sleep(1.2)
                                if await self._has_visible_login_input(page):
                                    return True
                    except Exception:
                        continue
            await asyncio.sleep(0.8)
        return await self._has_visible_login_input(page)

    async def _inspect_login_state(self, page) -> tuple[bool, str]:
        """Check whether the Hirist session is authenticated via API validate + DOM."""
        # 1. Authoritative check against Hirist auth validation endpoint (supports .com & .tech)
        current_url = (getattr(page, "url", "") or "").lower()
        validate_urls = (
            ["https://gladiator.hirist.com/auth/validate", "https://gladiator.hirist.tech/auth/validate"]
            if "hirist.com" in current_url
            else ["https://gladiator.hirist.tech/auth/validate", "https://gladiator.hirist.com/auth/validate"]
        )
        for vurl in validate_urls:
            try:
                auth_data = await page.evaluate(
                    f"""async () => {{
                        try {{
                            const r = await fetch('{vurl}', {{ credentials: 'include' }});
                            if (!r.ok) return null;
                            return await r.json();
                        }} catch (e) {{
                            return null;
                        }}
                    }}"""
                )
                if isinstance(auth_data, dict) and not auth_data.get("error"):
                    user = auth_data.get("data") if isinstance(auth_data.get("data"), dict) else auth_data
                    name = str(
                        user.get("name")
                        or user.get("firstName")
                        or user.get("fullName")
                        or user.get("email")
                        or user.get("mobile")
                        or ""
                    ).strip()
                    return True, name or "Verified Hirist Account"
            except Exception:
                continue

        # 2. Fallback DOM check
        try:
            login_btns = page.locator("button:has-text('Login')")
            login_visible = False
            for idx in range(await login_btns.count()):
                b = login_btns.nth(idx)
                if await b.is_visible() and (await b.inner_text()).strip().lower() == "login":
                    login_visible = True
                    break

            body_text = (await page.inner_text("body"))[:2500] if await page.locator("body").count() else ""
            body_low = body_text.lower()
            has_auth_marker = any(
                m in body_low for m in ("applied jobs", "my jobs", "recommended jobs", "logout", "sign out")
            )
            if not login_visible and has_auth_marker:
                return True, "Verified Hirist Account"
        except Exception:
            pass

        return False, ""

    async def open_login_window(self) -> dict:
        """Open a visible browser window at Hirist.tech login on desktop systems."""
        if not has_desktop_display():
            self.last_error = "No desktop display on this server. Use Headless Login or Import Cookies instead."
            self.activity = self.last_error
            return self.status_snapshot()
        async with self._login_lock:
            self.headless_mode = False
            _ctx, page = await self._get_page(headless=False)
            await page.goto("https://www.hirist.tech/", wait_until="domcontentloaded", timeout=30000)
            await asyncio.sleep(1.5)
            await self._open_login_dialog(page)
            await page.bring_to_front()
            self.login_window_open = True
            self.last_error = ""
            self.activity = "Hirist.tech browser window opened. Sign in with Mobile/OTP, then click 'Test Account Access'."
            return self.status_snapshot()

    async def request_mobile_otp(self, mobile: str) -> dict:
        """Start headless Hirist.tech login with mobile number and trigger OTP."""
        digits = self.normalize_mobile_number(mobile)
        if not digits:
            self.last_error = "Enter a valid 10-digit Indian mobile number (starting with 6-9)."
            self.activity = self.last_error
            return self.status_snapshot()

        async with self._login_lock:
            self.headless_mode = True
            self.otp_required = False
            self.last_error = ""
            self.activity = f"Opening Hirist.tech login headlessly to send OTP to +91 {digits}..."
            try:
                _ctx, page = await self._get_page(headless=True)
                await page.goto("https://www.hirist.tech/", wait_until="domcontentloaded", timeout=30000)
                await asyncio.sleep(1.5)

                ok, name_guess = await self._inspect_login_state(page)
                if ok:
                    self.account_accessible = True
                    self.account_name = name_guess
                    self.activity = f"Headless Hirist.tech session active ({self.account_name})."
                    return self.status_snapshot()

                await self._open_login_dialog(page)

                # Switch to OTP login mode if password mode is currently shown
                for otp_toggle in (
                    "div[role='dialog'] button:has-text('Use OTP')",
                    "div[role='dialog'] button:has-text('Login with OTP')",
                    "div[role='dialog'] span:has-text('Use OTP')",
                    "button:has-text('Use OTP')",
                    "button:has-text('Login with OTP')",
                ):
                    loc = page.locator(otp_toggle).first
                    try:
                        if await loc.count() > 0 and await loc.is_visible():
                            await loc.click()
                            await asyncio.sleep(0.6)
                            break
                    except Exception:
                        continue

                mob_ok = await self._fill_first_visible(
                    page,
                    [
                        "div[role='dialog'] input[name='otpIdentifier']",
                        "input[name='otpIdentifier']",
                        "div[role='dialog'] input[placeholder*='Email or Mobile' i]",
                        "input[placeholder*='Email or Mobile' i]",
                        "div[role='dialog'] input[placeholder*='Mobile' i]",
                        "input[placeholder*='Mobile Number' i]",
                        "div[role='dialog'] input[type='tel']",
                        "input[type='tel']",
                        "div[role='dialog'] input[type='text']",
                    ],
                    digits,
                )
                if not mob_ok:
                    body_low = ((await page.inner_text("body"))[:2500] if await page.locator("body").count() else "").lower()
                    has_captcha = any(
                        tok in body_low for tok in ("captcha", "verify you are human", "access denied", "cloudflare")
                    ) or (await page.locator("iframe[src*='captcha' i], iframe[src*='recaptcha' i]").count() > 0)
                    self.account_accessible = False
                    if has_captcha:
                        self.last_error = (
                            "Hirist requested CAPTCHA/human verification from this server. "
                            "Log in on your browser and paste cookies into 'Import Cookies'."
                        )
                    else:
                        self.last_error = (
                            f"Could not locate Hirist mobile number input on {getattr(page, 'url', 'hirist')}. "
                            "Use 'Open Desktop Browser Login' or 'Import Cookies'."
                        )
                    self.activity = self.last_error
                    return self.status_snapshot()

                clicked = False
                for btn_sel in (
                    "div[role='dialog'] button:has-text('Get OTP')",
                    "button:has-text('Get OTP')",
                    "div[role='dialog'] button:has-text('Send OTP')",
                    "button:has-text('Send OTP')",
                    "div[role='dialog'] button:has-text('Request OTP')",
                    "div[role='dialog'] button:has-text('Continue')",
                    "div[role='dialog'] button[type='submit']",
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
                    self.activity = f"Headless Hirist login succeeded ({self.account_name})."
                    return self.status_snapshot()

                dialog_loc = page.locator("div[role='dialog']")
                dialog_text = (
                    (await dialog_loc.first.inner_text())[:2500]
                    if await dialog_loc.count() > 0
                    else ((await page.inner_text("body"))[:2500] if await page.locator("body").count() else "")
                )
                dialog_low = dialog_text.lower()

                has_captcha = any(
                    tok in dialog_low for tok in ("captcha", "verify you are human", "robot", "access denied")
                ) or (await page.locator("iframe[src*='captcha' i], iframe[src*='recaptcha' i]").count() > 0)
                if has_captcha:
                    self.account_accessible = False
                    self.last_error = (
                        "Hirist requested CAPTCHA/human verification from this server. "
                        "Log in on your browser and paste cookies into 'Import Cookies'."
                    )
                    self.activity = self.last_error
                    return self.status_snapshot()

                err_msg = ""
                for err_sel in (
                    "div[role='dialog'] p.Mui-error",
                    "div[role='dialog'] [role='alert']",
                    "div[role='dialog'] [class*='error' i]",
                ):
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
                        "div[role='dialog'] input[maxlength='1'], "
                        "div[role='dialog'] input[name*='otp' i], "
                        "div[role='dialog'] input[placeholder*='OTP' i]"
                    ).count()
                    > 0
                )
                if not err_msg and (
                    otp_visible or any(t in dialog_low for t in ("otp sent", "enter otp", "resend otp", "verify otp", "one time password"))
                ):
                    self.account_accessible = False
                    self.otp_required = True
                    self.activity = f"OTP requested for +91 {digits} on Hirist. Enter the OTP below and click 'Verify OTP'."
                    return self.status_snapshot()

                self.account_accessible = False
                self.last_error = err_msg or "Could not trigger Hirist OTP. Try 'Import Cookies' instead."
                self.activity = self.last_error
            except Exception as exc:
                self.account_accessible = False
                self.last_error = str(exc)
                self.activity = f"Hirist OTP request failed: {exc}"
            return self.status_snapshot()

    async def submit_otp(self, otp: str) -> dict:
        """Submit mobile OTP inside the active headless Hirist login modal."""
        return await self._submit_otp_common(
            otp=otp,
            split_selector="div[role='dialog'] input[maxlength='1'], input[maxlength='1']",
            single_selectors=[
                "div[role='dialog'] input[placeholder*='OTP' i]",
                "div[role='dialog'] input[name*='otp' i]",
                "input[placeholder*='OTP' i]",
                "input[name*='otp' i]",
                "input[autocomplete='one-time-code']",
                "div[role='dialog'] input[maxlength='6']",
                "div[role='dialog'] input[maxlength='4']",
                "div[role='dialog'] input[type='tel']",
                "div[role='dialog'] input[type='text']",
            ],
            verify_selectors=(
                "div[role='dialog'] button:has-text('Verify')",
                "div[role='dialog'] button:has-text('Submit')",
                "div[role='dialog'] button:has-text('Login')",
                "div[role='dialog'] button[type='submit']",
                "button:has-text('Verify OTP')",
                "button:has-text('Verify')",
            ),
            error_selectors=(
                "div[role='dialog'] p.Mui-error",
                "div[role='dialog'] [role='alert']",
                "div[role='dialog'] [class*='error' i]",
                "p.Mui-error",
            ),
        )

    async def test_account_access(self, headless: Optional[bool] = None) -> dict:
        """Verify whether the Hirist.tech session is logged in and job search is accessible."""
        use_headless = self.headless_mode if headless is None else headless
        async with self._login_lock:
            self.activity = "Testing Hirist.tech account accessibility..."
            try:
                _ctx, page = await self._get_page(headless=use_headless)
                await page.goto("https://www.hirist.tech/", wait_until="domcontentloaded", timeout=30000)
                await asyncio.sleep(2.0)

                ok, name_guess = await self._inspect_login_state(page)
                if ok:
                    self.account_accessible = True
                    self.account_name = name_guess
                    self.otp_required = False
                    self.last_error = ""
                    self.activity = f"Hirist account accessible ({self.account_name}). Ready to start search."
                else:
                    self.account_accessible = False
                    self.account_name = ""
                    self.activity = "Not logged in yet on Hirist. Sign in headlessly (or import cookies), then re-test."
            except Exception as exc:
                self.account_accessible = False
                self.last_error = str(exc)
                self.activity = f"Hirist access check failed: {exc}"
            return self.status_snapshot()

    def export_hirist_excel(self, criteria: SearchCriteria) -> str:
        """Create separate hirist_jobs_<timestamp>.xlsx with Matched + Unmatched/Unfiltered sheets."""
        return self.export_portal_excel(criteria)

    async def _submit_search_via_ui(self, page, kw_query: str, loc_label: str) -> bool:
        """Type keyword into Hirist homepage search bar and click Search."""
        self.activity = f"Opening Hirist search bar for '{kw_query}' ({loc_label})..."
        await page.goto("https://www.hirist.tech/", wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(1.5)
        await self._dismiss_overlays(page)

        kw_ok = await self._fill_first_visible(
            page,
            [
                "input[name='query']",
                "input[placeholder*='Search Jobs' i]",
            ],
            kw_query,
        )
        if not kw_ok:
            return False

        await page.keyboard.press("Escape")
        await asyncio.sleep(0.25)

        for btn_sel in ("button:has-text('Search')", "button[type='submit']"):
            btns = page.locator(btn_sel)
            for idx in range(await btns.count()):
                btn = btns.nth(idx)
                try:
                    if await btn.is_visible() and (await btn.inner_text()).strip().lower() == "search":
                        await btn.click()
                        await asyncio.sleep(2.5)
                        return True
                except Exception:
                    continue

        await page.keyboard.press("Enter")
        await asyncio.sleep(2.5)
        return True

    async def _click_next_page(self, page) -> bool:
        """Paginate via Hirist MUI Pagination Next link."""
        for next_sel in (
            "a.MuiPaginationItem-previousNext:has-text('Next')",
            "a:has-text('Next')",
            "button:has-text('Next')",
        ):
            btn = page.locator(next_sel).last
            try:
                if await btn.count() > 0 and await btn.is_visible():
                    cls = (await btn.get_attribute("class")) or ""
                    disabled = await btn.get_attribute("disabled")
                    aria_disabled = await btn.get_attribute("aria-disabled")
                    if disabled is not None or aria_disabled == "true" or "disabled" in cls.lower():
                        return False
                    await btn.click()
                    await asyncio.sleep(2.5)
                    return True
            except Exception:
                continue
        return False

    async def _enrich_jobs_hr_contacts(self, ctx, jobs: list[JobListing], max_fetch: int = 8) -> None:
        """Inspect Hirist detail pages for top jobs to enrich description & extract HR contacts."""
        fetched = 0
        for job in jobs:
            if self._stop_event.is_set() or fetched >= max_fetch:
                break
            link_low = (job.apply_link or "").lower()
            if job.hr_contact or ("hirist.tech" not in link_low and "hirist.com" not in link_low):
                continue
            fetched += 1
            try:
                resp = await ctx.request.get(job.apply_link, timeout=9000)
                if resp.status != 200:
                    continue
                body = await resp.text()
                soup = BeautifulSoup(body, "html.parser")
                next_script = soup.find("script", id="__NEXT_DATA__")
                extra_text = ""
                if next_script and next_script.string:
                    try:
                        data = json.loads(next_script.string)
                        pp = data.get("props", {}).get("pageProps", {})
                        seo = pp.get("seoConfig") or {}
                        mandate = pp.get("jobMandateInfo") or {}
                        if job.company == "Hirist Employer" and mandate.get("companyName"):
                            job.company = str(mandate["companyName"]).strip()
                        extra_text = " ".join(
                            str(v) for v in (seo.get("description"), mandate.get("companyName"), mandate.get("jobTags")) if v
                        )
                    except Exception:
                        pass
                plain = strip_html(extra_text or body, max_len=5000)
                info = extract_hr_contacts(plain)
                if info["has_contact"]:
                    job.hr_contact = str(info["contact_summary"])
                if extra_text and len(extra_text) > len(job.description):
                    job.description = f"{job.description} | {strip_html(extra_text, max_len=500)}"
            except Exception:
                continue

    async def _run_hirist_worker(
        self,
        worker_idx: int,
        total_workers: int,
        kw_query: str,
        ctx,
        sem: asyncio.Semaphore,
        criteria: SearchCriteria,
        loc_label: str,
        exp_float: float,
    ) -> None:
        """Run one Hirist keyword worker in its own tab and merge into single Excel + SQLite."""
        async with sem:
            if self._stop_event.is_set():
                return
            page = await ctx.new_page()
            captured_payloads: list[dict] = []

            async def _on_response(resp) -> None:
                if ("gladiator.hirist.tech/job/search" in resp.url or "gladiator.hirist.com/job/search" in resp.url) and resp.status == 200:
                    try:
                        payload = await resp.json()
                        if isinstance(payload, dict) and payload.get("data"):
                            captured_payloads.append(payload)
                    except Exception:
                        pass

            page.on("response", lambda r: asyncio.create_task(_on_response(r)))
            try:
                target_url = build_hirist_search_url(kw_query, criteria.location, exp_float, page_no=1)
                self.activity = f"[W{worker_idx}/{total_workers}] Searching Hirist for '{kw_query}' ({loc_label})..."
                await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)

                page_no = 1
                while not self._stop_event.is_set() and page_no <= 15:
                    self.activity = (
                        f"[W{worker_idx}/{total_workers}] Hirist '{kw_query}' p.{page_no} "
                        f"({len(self.raw_collected)} unique jobs)..."
                    )
                    try:
                        await page.wait_for_selector("div.joblist-card-v2", timeout=9000)
                    except Exception:
                        pass
                    await asyncio.sleep(1.0)

                    merged_page: dict[str, JobListing] = {}
                    while captured_payloads:
                        payload = captured_payloads.pop(0)
                        for job in parse_hirist_api_payload(payload):
                            merged_page[job.apply_link] = job

                    html = await page.content()
                    for dom_job in parse_hirist_dom_html(html):
                        if dom_job.apply_link not in merged_page:
                            merged_page[dom_job.apply_link] = dom_job

                    found = list(merged_page.values())
                    self.pages_scanned += 1

                    if found:
                        await self._enrich_jobs_hr_contacts(ctx, found, max_fetch=6)
                        async with self._export_lock:
                            for job in found:
                                self.raw_collected[job.apply_link] = job
                            self._persist_categorized(found, criteria)
                            self.export_hirist_excel(criteria)
                            self.activity = (
                                f"[W{worker_idx}/{total_workers}] '{kw_query}' p.{page_no}: +{len(found)} jobs | "
                                f"Total: {len(self.raw_collected)} "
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
                self.last_error = f"Hirist worker {worker_idx} ({kw_query}): {exc}"
            finally:
                try:
                    if not page.is_closed():
                        await page.close()
                except Exception:
                    pass

    async def _search_loop(self, criteria: SearchCriteria) -> None:
        queries = collect_search_keywords(criteria.keywords, criteria.resume_skills, fallback="software engineer")
        loc_label, _loc_id = _normalize_hirist_location(criteria.location)
        exp_float = float(criteria.experience_years or 0.0)

        try:
            ctx, _seed_page = await self._get_page(headless=self.headless_mode)
            max_concurrent = min(len(queries), 3)

            while not self._stop_event.is_set():
                if getattr(_seed_page, "is_closed", lambda: True)():
                    ctx, _seed_page = await self._get_page(headless=self.headless_mode)

                sem = asyncio.Semaphore(max(1, max_concurrent))
                self.activity = f"Running {len(queries)} Hirist keyword worker(s) into single Excel..."
                worker_tasks = [
                    asyncio.create_task(
                        self._run_hirist_worker(
                            idx,
                            len(queries),
                            kw_query,
                            ctx,
                            sem,
                            criteria,
                            loc_label,
                            exp_float,
                        )
                    )
                    for idx, kw_query in enumerate(queries, start=1)
                ]
                await asyncio.gather(*worker_tasks, return_exceptions=True)

                self.cycles_completed += 1
                self.activity = (
                    f"Completed Hirist cycle {self.cycles_completed} across {len(queries)} keyword(s) "
                    f"({len(self.raw_collected)} jobs). Waiting before next cycle..."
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
            self.activity = f"Hirist search stopped with error: {exc}"
        finally:
            if self.raw_collected:
                async with self._export_lock:
                    self.export_hirist_excel(criteria)
