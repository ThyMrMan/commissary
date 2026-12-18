"""Single idle-sleeping asyncio scheduler — zero busy polling threads."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from backend.clients.plex import PlexClient
from backend.clients.prowlarr import ProwlarrClient
from backend.clients.qbittorrent import QBittorrentClient
from backend.clients.tmdb import TMDBClient
from backend.clients.tvdb import TVDBClient
from backend.config import SettingsStore
from backend.db import Database
from backend.engine.acquisition import run_rss_sync, run_wishlist_drain
from backend.engine.download_monitor import DownloadMonitor
from backend.engine.events import EventBus
from backend.engine.library_sync import sync_plex_libraries
from backend.engine.show_monitor import sync_monitored_shows

logger = logging.getLogger("commissary.scheduler")


class Scheduler:
    """Runs all periodic jobs and active download polling inside ONE asyncio task."""

    def __init__(
        self,
        db: Database,
        settings: SettingsStore,
        tmdb: TMDBClient,
        tvdb: TVDBClient,
        prowlarr: ProwlarrClient,
        qbit: QBittorrentClient,
        plex: PlexClient,
        events: EventBus,
    ):
        self.db = db
        self.settings = settings
        self.tmdb = tmdb
        self.tvdb = tvdb
        self.prowlarr = prowlarr
        self.qbit = qbit
        self.plex = plex
        self.events = events
        self.monitor = DownloadMonitor(db, settings, qbit, plex, events)
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._last_run: dict[str, float] = {}
        self._running_jobs: set[str] = set()

    def start(self) -> None:
        if self._task is None or self._task.done():
            self.monitor.recover_stuck_imports()
            self._stop.clear()
            self._task = asyncio.create_task(self._loop(), name="commissary-scheduler")

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=5.0)
            except TimeoutError:
                self._task.cancel()
            self._task = None

    def wake(self) -> None:
        self._wake.set()

    async def trigger_job(self, name: str) -> dict[str, Any]:
        if name in self._running_jobs:
            return {"status": "already_running", "job": name}
        self._running_jobs.add(name)
        run_id = self.db.record_job_start(name)
        self.events.publish("job:update", {"job": name, "status": "running"})
        try:
            if name == "plex_sync":
                res = await sync_plex_libraries(self.db, self.plex, self.tmdb, self.tvdb)
            elif name == "rss_sync":
                res = await run_rss_sync(self.db, self.settings, self.prowlarr, self.qbit)
            elif name == "wishlist_drain":
                res = await run_wishlist_drain(self.db, self.settings, self.prowlarr, self.qbit, self.tmdb)
            elif name == "show_monitor":
                res = await sync_monitored_shows(self.db, self.tmdb, self.tvdb)
            elif name == "download_poll":
                res = await self.monitor.tick()
            else:
                res = {"status": "error", "reason": f"Unknown job {name}"}

            status = str(res.get("status") or "completed")
            summary = ", ".join(f"{k}={v}" for k, v in res.items() if k != "status" and not isinstance(v, (list, dict)))
            self.db.record_job_finish(run_id, status, summary=summary, details=res)
            self._last_run[name] = time.monotonic()
            logger.info("Job %s finished (%s): %s", name, status, summary)
            self.events.publish("job:update", {"job": name, "status": status, "summary": summary})
            if name in ("rss_sync", "wishlist_drain") and res.get("grabbed", 0) > 0:
                self.wake()
            return res
        except Exception as exc:
            logger.exception("Job %s failed: %s", name, exc)
            self.db.record_job_finish(run_id, "failed", summary=str(exc))
            self.events.publish("job:update", {"job": name, "status": "failed", "summary": str(exc)})
            return {"status": "failed", "error": str(exc)}
        finally:
            self._running_jobs.discard(name)

    def _next_sleep_seconds(self, now: float) -> float:
        waits: list[float] = [300.0]  # max idle sleep cap: 5 minutes
        if self.monitor.has_active():
            poll_s = max(5, int(self.settings.get("schedule.download_poll_seconds", 10) or 10))
            waits.append(float(poll_s))

        intervals = {
            "rss_sync": int(self.settings.get("schedule.rss_interval_minutes", 15) or 0) * 60,
            "wishlist_drain": int(self.settings.get("schedule.wishlist_interval_minutes", 30) or 0) * 60,
            "plex_sync": int(self.settings.get("schedule.plex_sync_interval_minutes", 360) or 0) * 60,
            "show_monitor": int(self.settings.get("schedule.show_monitor_interval_minutes", 360) or 0) * 60,
        }
        for job, interval in intervals.items():
            if interval <= 0:
                continue
            last = self._last_run.get(job, now)  # don't stampede all jobs at boot
            remaining = max(1.0, (last + interval) - now)
            waits.append(remaining)
        return min(waits)

    async def _loop(self) -> None:
        now = time.monotonic()
        # Baseline timers so startup stays instant and quiet
        for j in ("rss_sync", "wishlist_drain", "plex_sync", "show_monitor"):
            self._last_run.setdefault(j, now)

        while not self._stop.is_set():
            now = time.monotonic()
            if self.monitor.has_active():
                try:
                    await self.monitor.tick()
                except Exception as exc:
                    logger.exception("DownloadMonitor tick failed: %s", exc)

            for job, key in (
                ("rss_sync", "schedule.rss_interval_minutes"),
                ("wishlist_drain", "schedule.wishlist_interval_minutes"),
                ("plex_sync", "schedule.plex_sync_interval_minutes"),
                ("show_monitor", "schedule.show_monitor_interval_minutes"),
            ):
                interval = int(self.settings.get(key, 0) or 0) * 60
                if interval > 0 and (now - self._last_run.get(job, now)) >= interval:
                    await self.trigger_job(job)

            sleep_for = self._next_sleep_seconds(time.monotonic())
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=sleep_for)
            except TimeoutError:
                pass
