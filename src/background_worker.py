from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Optional

import httpx

from src.agent import load_profile
from src.company_discovery import discover_companies_from_jobs, run_discovery_batch
from src.crawlers.aggregators import crawl_aggregators
from src.crawlers.ats_crawlers import crawl_single_company
from src.crawlers.base import DEFAULT_HEADERS
from src.crawlers.linkedin_crawler import crawl_linkedin
from src.database import JobDatabase
from src.models import JobListing


class BackgroundCrawlerDaemon:
    """Continuously discovers Indian company career pages and crawls them in the background with Pause/Resume."""

    def __init__(self, db: JobDatabase, batch_size: int = 25, max_concurrency: int = 25) -> None:
        self.db = db
        self.batch_size = batch_size
        self.max_concurrency = max_concurrency

        self._task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()
        self._resume_event = asyncio.Event()
        self._resume_event.set()  # Not paused by default when started

        self.state: str = "stopped"  # running | paused | stopped
        self.activity: str = "Idle"
        self.cycle_count: int = 0
        self.batches_in_cycle: int = 0
        self.last_updated: str = ""
        self.last_error: str = ""

    def start(self) -> bool:
        """Start (or resume) the continuous background crawler."""
        if self._task and not self._task.done():
            if self.state == "paused":
                return self.resume()
            return False
        self._stop_event.clear()
        self._resume_event.set()
        self.state = "running"
        self.db.set_state("daemon_paused", "false")
        self.activity = "Starting background company discovery & career page crawler..."
        self._task = asyncio.create_task(self._loop())
        return True

    def pause(self) -> bool:
        """Pause the background crawler immediately between operations."""
        if self.state != "running":
            return False
        self._resume_event.clear()
        self.state = "paused"
        self.db.set_state("daemon_paused", "true")
        self.activity = "Paused by user. Click Resume to continue crawling."
        self.last_updated = datetime.now(timezone.utc).isoformat()
        return True

    def resume(self) -> bool:
        """Resume a paused background crawler."""
        if not self._task or self._task.done():
            return self.start()
        self._resume_event.set()
        self.state = "running"
        self.db.set_state("daemon_paused", "false")
        self.activity = "Resumed background crawling & company discovery."
        self.last_updated = datetime.now(timezone.utc).isoformat()
        return True

    async def stop(self) -> None:
        """Stop the background crawler cleanly."""
        self._stop_event.set()
        self._resume_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self.state = "stopped"
        self.activity = "Stopped"

    def status_snapshot(self) -> dict:
        stats = self.db.get_stats()
        return {
            "state": self.state,
            "activity": self.activity,
            "cycle_count": self.cycle_count,
            "batches_in_cycle": self.batches_in_cycle,
            "last_updated": self.last_updated,
            "last_error": self.last_error,
            **stats,
        }

    async def _wait_if_paused(self) -> bool:
        """Wait while paused; return False if stop requested."""
        while not self._resume_event.is_set():
            self.state = "paused"
            await asyncio.sleep(0.25)
            if self._stop_event.is_set():
                return False
        if self._stop_event.is_set():
            return False
        self.state = "running"
        return True

    async def _loop(self) -> None:
        # Ensure DB is seeded from initial CSV on startup
        self.db.seed_from_csv()

        while not self._stop_event.is_set():
            if not await self._wait_if_paused():
                break

            try:
                self.batches_in_cycle += 1
                profile = load_profile()
                keywords = profile.get("keywords") or ["Python", "Software Engineer", "Backend"]
                location = profile.get("location") or "India"
                exp_years = float(profile.get("experience_years") or 2.0)

                # 1. Every 3rd batch, run automatic company & career URL discovery
                if self.batches_in_cycle % 3 == 1:
                    self.activity = "Discovering new Indian companies & career URLs (ATS + Wikidata)..."
                    self.last_updated = datetime.now(timezone.utc).isoformat()
                    added, msg = await run_discovery_batch(self.db, batch_size=25)
                    self.activity = msg

                if not await self._wait_if_paused():
                    break

                # 2. Crawl next batch of company career pages from SQLite
                batch = self.db.get_companies_for_crawl(limit=self.batch_size, stale_hours=6)
                if batch:
                    names_preview = ", ".join(c.name for _, c in batch[:3])
                    self.activity = f"Crawling {len(batch)} career pages ({names_preview}...)..."
                    self.last_updated = datetime.now(timezone.utc).isoformat()

                    sem = asyncio.Semaphore(self.max_concurrency)
                    limits = httpx.Limits(
                        max_keepalive_connections=self.max_concurrency,
                        max_connections=self.max_concurrency * 2,
                    )
                    batch_jobs: list[JobListing] = []
                    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, timeout=15.0, limits=limits) as client:
                        results = await asyncio.gather(
                            *[crawl_single_company(client, comp, keywords, sem) for _, comp in batch],
                            return_exceptions=True,
                        )

                    for (comp_id, _comp), res in zip(batch, results):
                        if isinstance(res, list):
                            batch_jobs.extend(res)
                            self.db.mark_company_crawled(
                                comp_id,
                                jobs_found=len(res),
                                status="active" if res else "no_jobs",
                            )
                        else:
                            self.db.mark_company_crawled(comp_id, jobs_found=0, status="error")

                    if batch_jobs:
                        self.db.upsert_jobs(batch_jobs)
                    self.activity = (
                        f"Crawled {len(batch)} companies -> found {len(batch_jobs)} India openings. "
                        f"Stored in SQLite."
                    )

                if not await self._wait_if_paused():
                    break

                # 3. Every 5th batch, scan LinkedIn/Aggregators to discover new hiring companies
                if self.batches_in_cycle % 5 == 0:
                    self.activity = "Scanning LinkedIn India & aggregators to discover new companies..."
                    self.last_updated = datetime.now(timezone.utc).isoformat()
                    li_jobs, _ = await crawl_linkedin(keywords, location, exp_years, max_pages=1, enrich_top_n=8)
                    agg_jobs, _ = await crawl_aggregators(keywords, location)
                    combined = li_jobs + agg_jobs
                    if combined:
                        self.db.upsert_jobs(combined)
                        newly_added = await discover_companies_from_jobs(self.db, combined, max_probe=20)
                        self.activity = (
                            f"Indexed {len(combined)} board jobs & discovered {newly_added} new company career URLs."
                        )
                    self.cycle_count += 1

                self.last_error = ""
                self.last_updated = datetime.now(timezone.utc).isoformat()

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = str(exc)
                self.activity = f"Background cycle recovered from error: {exc}"
                self.last_updated = datetime.now(timezone.utc).isoformat()

            # Polite pause between batches while remaining responsive to Pause/Stop
            for _ in range(8):
                if self._stop_event.is_set() or not self._resume_event.is_set():
                    break
                await asyncio.sleep(0.25)
