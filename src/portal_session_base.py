from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Optional

from src.crawlers.base import DEFAULT_HEADERS, MAX_JOB_AGE_DAYS, is_job_within_max_age
from src.database import JobDatabase
from src.excel_exporter import export_jobs_to_excel
from src.filter_and_rank import partition_and_rank_jobs
from src.hr_database import HRDatabase
from src.models import JobListing, SearchCriteria, SourceStatus

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_DIR = BASE_DIR / "output"


def has_desktop_display() -> bool:
    """Return True if a local desktop display is available for non-headless login."""
    if os.name == "nt":
        return True
    return bool(os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY"))


def collect_search_keywords(
    keywords: list[str],
    resume_skills: list[str] | None = None,
    fallback: str = "software developer",
) -> list[str]:
    """Return deduplicated search keywords from user input, falling back to resume skills."""
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in keywords or []:
        k = " ".join(str(raw).split()).strip()
        if k and k.lower() not in seen:
            seen.add(k.lower())
            cleaned.append(k)
    if not cleaned and resume_skills:
        for raw in resume_skills:
            k = " ".join(str(raw).split()).strip()
            if k and k.lower() not in seen:
                seen.add(k.lower())
                cleaned.append(k)
    return cleaned or [fallback]


def chunk_keywords_pairs(keywords: list[str], pair_size: int = 2) -> list[str]:
    """Group keywords into comma-separated chunks of at most `pair_size` items."""
    cleaned = collect_search_keywords(keywords)
    size = max(1, int(pair_size))
    return [", ".join(cleaned[i : i + size]) for i in range(0, len(cleaned), size)]


def parse_cookie_input(raw: str, default_domain: str = ".naukri.com") -> list[dict]:
    """Parse JSON cookie export or raw 'k=v; k2=v2' header into Playwright cookies."""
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
                "domain": str(c.get("domain") or default_domain),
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
                "domain": default_domain,
                "path": "/",
                "secure": True,
            }
        )
    return cookies


class PortalSessionWorker:
    """Shared persistent-browser worker for authenticated headless OTP login and continuous job search."""

    PORTAL_NAME: str = "Portal"
    HEADLESS_ENV_VAR: str = "PORTAL_HEADLESS"
    COOKIE_DOMAIN: str = ".example.com"
    FILE_PREFIX: str = "portal_jobs"
    LATEST_FILENAME: str = "latest_portal_jobs.xlsx"
    SOURCE_LABEL: str = "Portal (Authenticated Browser)"

    def __init__(
        self,
        db: JobDatabase,
        profile_dir: Path,
        output_dir: str | Path = DEFAULT_OUTPUT_DIR,
        hr_db: HRDatabase | None = None,
    ) -> None:
        self.db = db
        self.hr_db = hr_db or HRDatabase(db.db_path.parent / "hr_contacts.db")
        self.output_dir = Path(output_dir)
        self.profile_dir = Path(profile_dir)
        self.profile_dir.mkdir(parents=True, exist_ok=True)

        self._pw = None
        self._context = None
        self._context_headless: Optional[bool] = None
        self._login_lock = asyncio.Lock()
        self._export_lock = asyncio.Lock()

        self._task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()

        self.headless_mode: bool = self._default_headless()
        self.login_window_open: bool = False
        self.otp_required: bool = False
        self.account_accessible: bool = False
        self.account_name: str = ""
        self.search_state: str = "idle"  # idle | running | stopping | completed | error
        self.activity: str = (
            f"Step 1: Enter Mobile Number & Send OTP (headless) or Import Cookies / Open Desktop Login, then Start Search."
        )
        self.pages_scanned: int = 0
        self.cycles_completed: int = 0
        self.raw_collected: dict[str, JobListing] = {}
        self.matched_count: int = 0
        self.unmatched_count: int = 0
        self.last_excel_path: str = ""
        self.last_error: str = ""
        self._session_filename: Optional[str] = None

    @classmethod
    def _default_headless(cls) -> bool:
        env_val = os.getenv(cls.HEADLESS_ENV_VAR, "").strip().lower()
        if env_val in {"1", "true", "yes", "on"}:
            return True
        if env_val in {"0", "false", "no", "off"}:
            return False
        return not has_desktop_display()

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

    def _mark_context_closed(self) -> None:
        self._context = None
        self._context_headless = None
        self.login_window_open = False

    async def _ensure_context(self, headless: Optional[bool] = None):
        """Reuse or launch a persistent Chromium/Chrome/Edge browser context."""
        from playwright.async_api import async_playwright

        use_headless = self.headless_mode if headless is None else headless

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
        last_exc = None
        for channel in ("chrome", "msedge", None):
            try:
                kwargs = {
                    "user_data_dir": str(self.profile_dir),
                    "headless": use_headless,
                    "args": launch_args,
                    "viewport": {"width": 1280, "height": 840},
                    "user_agent": DEFAULT_HEADERS["User-Agent"],
                    "locale": "en-IN",
                }
                if channel:
                    kwargs["channel"] = channel
                self._context = await self._pw.chromium.launch_persistent_context(**kwargs)
                self._context_headless = use_headless
                try:
                    self._context.on("close", lambda _c: self._mark_context_closed())
                except Exception:
                    pass
                return self._context
            except Exception as exc:
                last_exc = exc
                continue
        raise RuntimeError(f"Could not launch Chromium/Chrome/Edge for {self.PORTAL_NAME} session: {last_exc}")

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

    async def _close_context(self) -> None:
        if self._context is not None:
            try:
                await self._context.close()
            except Exception:
                pass
            self._context = None
        self._context_headless = None
        if self._pw is not None:
            try:
                await self._pw.stop()
            except Exception:
                pass
            self._pw = None
        self.login_window_open = False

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

    async def _inspect_login_state(self, page) -> tuple[bool, str]:
        raise NotImplementedError

    async def test_account_access(self, headless: Optional[bool] = None) -> dict:
        raise NotImplementedError

    async def _search_loop(self, criteria: SearchCriteria) -> None:
        raise NotImplementedError

    async def _submit_otp_common(
        self,
        otp: str,
        split_selector: str,
        single_selectors: list[str],
        verify_selectors: tuple[str, ...],
        error_selectors: tuple[str, ...],
    ) -> dict:
        """Shared headless OTP submission for split or single OTP boxes."""
        clean_otp = re.sub(r"\s+", "", otp or "")
        if not clean_otp:
            self.last_error = "Enter the OTP code first."
            self.activity = self.last_error
            return self.status_snapshot()

        async with self._login_lock:
            try:
                _ctx, page = await self._get_page(headless=True)

                otp_filled = False
                split_boxes = page.locator(split_selector)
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
                    otp_filled = await self._fill_first_visible(page, single_selectors, clean_otp)

                if not otp_filled:
                    self.last_error = "OTP field not found. Enter your mobile number and click 'Send OTP' first."
                    self.activity = self.last_error
                    return self.status_snapshot()

                clicked = False
                for btn_sel in verify_selectors:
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
                    self.activity = (
                        f"Mobile OTP verified ({self.account_name}). Ready to start {self.PORTAL_NAME} search."
                    )
                else:
                    err_msg = ""
                    for err_sel in error_selectors:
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
        """Import session cookies into the persistent headless browser context and verify access."""
        try:
            cookies = parse_cookie_input(raw_cookies, default_domain=self.COOKIE_DOMAIN)
        except Exception as exc:
            self.last_error = f"Invalid cookie format: {exc}"
            self.activity = self.last_error
            return self.status_snapshot()

        if not cookies:
            self.last_error = f"Paste JSON cookies or a 'Cookie:' header string from a logged-in {self.PORTAL_NAME} browser."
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

    def start_background_search(self, criteria: SearchCriteria) -> dict:
        """Start continuous background portal search until Stop is clicked."""
        if self._task and not self._task.done():
            return self.status_snapshot()
        self._stop_event.clear()
        self.search_state = "running"
        self.pages_scanned = 0
        self.cycles_completed = 0
        self.raw_collected = {}
        self.matched_count = 0
        self.unmatched_count = 0
        self.last_error = ""
        self._session_filename = f"{self.FILE_PREFIX}_{datetime.now(timezone.utc).strftime('%Y-%m-%d_%H%M%S')}.xlsx"
        self.activity = f"Starting continuous {self.PORTAL_NAME} background search..."
        self._task = asyncio.create_task(self._search_loop(criteria))
        return self.status_snapshot()

    async def stop_and_export(self, criteria: SearchCriteria) -> dict:
        """Stop continuous search and generate the separate portal Excel file."""
        if self._task and not self._task.done():
            self.search_state = "stopping"
            self.activity = f"Stopping {self.PORTAL_NAME} background search & generating Excel..."
            self._stop_event.set()
            try:
                await asyncio.wait_for(self._task, timeout=15.0)
            except asyncio.TimeoutError:
                self._task.cancel()
            except Exception:
                pass
        path = self.export_portal_excel(criteria)
        self.search_state = "completed"
        self.activity = f"Stopped. Exported separate {self.PORTAL_NAME} Excel: {Path(path).name}"
        return self.status_snapshot()

    def _persist_categorized(self, jobs_batch: list[JobListing], criteria: SearchCriteria) -> tuple[list[JobListing], list[tuple[JobListing, str]]]:
        """Categorize jobs into matched vs unmatched and store all of them in SQLite + HR DB."""
        matched, unmatched = partition_and_rank_jobs(jobs_batch, criteria)
        self.db.upsert_categorized_jobs(matched, unmatched)
        self.hr_db.upsert_hr_from_jobs(jobs_batch, search_keywords=criteria.keywords)
        return matched, unmatched

    def export_portal_excel(self, criteria: SearchCriteria) -> str:
        """Create separate portal Excel with Matched + Unmatched/Unfiltered sheets and persist categories."""
        raw_list = [j for j in self.raw_collected.values() if is_job_within_max_age(j.posted_at, MAX_JOB_AGE_DAYS)]
        matched, unmatched = partition_and_rank_jobs(raw_list, criteria)
        self.matched_count = len(matched)
        self.unmatched_count = len(unmatched)
        if raw_list:
            self.db.upsert_categorized_jobs(matched, unmatched)

        statuses = [
            SourceStatus(
                source=self.SOURCE_LABEL,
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
            file_prefix=self.FILE_PREFIX,
            latest_filename=self.LATEST_FILENAME,
            fixed_filename=self._session_filename,
        )
        self.last_excel_path = str(out_path)
        return self.last_excel_path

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
            "portal": self.PORTAL_NAME,
            "headless_mode": self.headless_mode,
            "desktop_display_available": has_desktop_display(),
            "login_window_open": self.login_window_open,
            "otp_required": self.otp_required,
            "account_accessible": self.account_accessible,
            "account_name": self.account_name,
            "search_state": self.search_state,
            "activity": self.activity,
            "pages_scanned": self.pages_scanned,
            "cycles_completed": self.cycles_completed,
            "raw_count": len(self.raw_collected),
            "matched_count": self.matched_count,
            "unmatched_count": self.unmatched_count,
            "hr_contacts_count": self.hr_db.get_stats()["total_hr_contacts"],
            "last_excel_path": self.last_excel_path,
            "last_error": self.last_error,
        }
