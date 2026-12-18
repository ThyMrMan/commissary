"""Active download monitor: qBittorrent poll -> RAR check -> settle -> rename -> import -> seed cleanup."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from backend.clients.plex import PlexClient
from backend.clients.qbittorrent import QBittorrentClient, map_torrent_path
from backend.config import SettingsStore
from backend.db import Database
from backend.domain.importer import execute_import, find_video_files, plan_import
from backend.domain.mediainfo import probe_file
from backend.domain.naming import build_episode_tokens, render_episode_path
from backend.domain.packed_release import PACKED, classify, list_directory_files, refusal_reason
from backend.domain.release_parse import parse_release
from backend.domain.settle import SettleTracker
from backend.engine.events import EventBus

logger = logging.getLogger("commissary.import")


class DownloadMonitor:
    """Polls qBittorrent ONLY while active downloads exist; sleeps completely when idle."""

    def __init__(
        self,
        db: Database,
        settings: SettingsStore,
        qbit: QBittorrentClient,
        plex: PlexClient,
        events: EventBus,
    ):
        self.db = db
        self.settings = settings
        self.qbit = qbit
        self.plex = plex
        self.events = events
        self.settle = SettleTracker(required_reads=2)
        self._checked_files: set[str] = set()
        self._stall_since: dict[str, float] = {}

    def has_active(self) -> bool:
        with self.db.read() as conn:
            row = conn.execute(
                "SELECT 1 FROM downloads WHERE status IN ('queued', 'downloading', 'settling', 'seeding') LIMIT 1"
            ).fetchone()
        return row is not None

    def recover_stuck_imports(self) -> int:
        """Reset any rows orphaned in 'importing' after a crash or container restart."""
        with self.db.write() as conn:
            cur = conn.execute(
                "UPDATE downloads SET status='settling', updated_at=datetime('now') WHERE status='importing'"
            )
            recovered = int(cur.rowcount or 0)
        if recovered:
            logger.warning("Recovered %d download(s) orphaned in 'importing' state -> 'settling'", recovered)
        return recovered

    async def tick(self) -> dict[str, int]:
        if not self.qbit.configured:
            return {"active": 0, "imported": 0, "failed": 0, "cleaned": 0}

        with self.db.read() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM downloads WHERE status IN ('queued', 'downloading', 'settling', 'seeding') ORDER BY id ASC"
                ).fetchall()
            ]
        if not rows:
            return {"active": 0, "imported": 0, "failed": 0, "cleaned": 0}

        hashes = [r["qbit_hash"] for r in rows if r.get("qbit_hash")]
        torrents_list = await self.qbit.list_torrents(hashes=hashes) if hashes else []
        by_hash = {t["hash"]: t for t in torrents_list}

        imported = 0
        failed = 0
        cleaned = 0

        for dl in rows:
            qhash = (dl.get("qbit_hash") or "").lower()
            t = by_hash.get(qhash)
            if dl["status"] == "seeding":
                if await self._check_seeding_done(dl, t):
                    cleaned += 1
                continue

            if not t:
                continue

            # Update progress
            if abs(float(dl.get("progress") or 0) - float(t["progress"])) >= 1.0:
                with self.db.write() as conn:
                    conn.execute(
                        "UPDATE downloads SET progress=?, size_bytes=?, updated_at=datetime('now') WHERE id=?",
                        (t["progress"], int(t["size_bytes"] or dl["size_bytes"]), dl["id"]),
                    )
                self.events.publish("download:update", {"id": dl["id"], "status": dl["status"], "progress": t["progress"]})

            # Failure from client
            if t["state"] == "failed":
                await self._fail_download(dl, f"qBittorrent reported {t['raw_state']}", blocklist=False)
                failed += 1
                continue

            # In-flight RAR-only refusal (checked once torrent metadata arrives)
            if qhash and qhash not in self._checked_files:
                try:
                    files = await self.qbit.list_files(qhash)
                except Exception:
                    files = []
                if files:
                    self._checked_files.add(qhash)
                    if classify(files) == PACKED:
                        msg = refusal_reason(files, before_finishing=True)
                        await self.qbit.remove_torrent(qhash, delete_files=True)
                        await self._fail_download(dl, msg, blocklist=True)
                        failed += 1
                        continue

            # Stall detection while downloading
            if t["state"] == "downloading":
                if t["dlspeed"] <= 0:
                    since = self._stall_since.setdefault(qhash, time.monotonic())
                    timeout_min = int(self.settings.get("qbittorrent.stall_timeout_minutes", 60) or 0)
                    if timeout_min > 0 and (time.monotonic() - since) >= timeout_min * 60:
                        action = str(self.settings.get("qbittorrent.stall_action", "abandon"))
                        if action == "pause":
                            await self.qbit.pause_torrent(qhash)
                            await self._fail_download(dl, "Stalled — paused in qBittorrent", blocklist=False)
                        else:
                            await self.qbit.remove_torrent(qhash, delete_files=True)
                            await self._fail_download(dl, "Stalled — abandoned and removed", blocklist=True)
                        self._stall_since.pop(qhash, None)
                        failed += 1
                        continue
                else:
                    self._stall_since.pop(qhash, None)
                continue

            # Wait if qBittorrent is actively moving/checking
            if t["state"] != "completed":
                continue

            # Resolve local path + settle gate
            lib = self._load_library(dl.get("target_library_id"))
            dl_roots = self.settings.get("qbittorrent.download_paths", ["/downloads"]) or []
            if isinstance(dl_roots, str):
                dl_roots = [r.strip() for r in dl_roots.split(",") if r.strip()]
            local_path = map_torrent_path(
                t["content_path"],
                mapping_from=str((lib or {}).get("path_mapping_from") or ""),
                mapping_to=str((lib or {}).get("path_mapping_to") or ""),
                fallback_roots=[str(p) for p in dl_roots],
                torrent_name=t["name"],
            )
            if not local_path or not os.path.exists(local_path):
                logger.warning(
                    "Download #%s (%s) completed in qBit at %r but not found locally (tried %r, roots=%s)",
                    dl["id"],
                    dl["release_title"],
                    t.get("content_path"),
                    local_path,
                    dl_roots,
                )
                continue

            if dl["status"] != "settling":
                with self.db.write() as conn:
                    conn.execute(
                        "UPDATE downloads SET status='settling', progress=100.0, src_path=?, updated_at=datetime('now') WHERE id=?",
                        (local_path, dl["id"]),
                    )
            if not self.settle.has_settled(str(dl["id"]), local_path):
                continue

            # Final packed-archive check on disk
            disk_files = list_directory_files(local_path)
            if classify(disk_files) == PACKED:
                msg = refusal_reason(disk_files, before_finishing=False)
                await self.qbit.remove_torrent(qhash, delete_files=True)
                await self._fail_download(dl, msg, blocklist=True)
                failed += 1
                continue

            try:
                ok, err = await self._import_completed(dl, local_path, lib)
            except Exception as exc:
                logger.exception("Unhandled error importing download #%s (%s)", dl["id"], dl["release_title"])
                ok, err = False, f"Import error: {exc}"
            if ok:
                imported += 1
            else:
                logger.error("Import failed for download #%s (%s): %s", dl["id"], dl["release_title"], err)
                await self._fail_download(dl, err or "Import failed", blocklist=False)
                failed += 1

        return {"active": len(rows), "imported": imported, "failed": failed, "cleaned": cleaned}

    def _load_library(self, lib_id: int | None) -> dict[str, Any] | None:
        if not lib_id:
            return None
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM libraries WHERE id = ?", (int(lib_id),)).fetchone()
        return dict(row) if row else None

    async def _import_completed(
        self, dl: dict[str, Any], local_path: str, lib: dict[str, Any] | None
    ) -> tuple[bool, str]:
        if not lib:
            return False, "No target library configured"
        with self.db.write() as conn:
            conn.execute("UPDATE downloads SET status='importing', updated_at=datetime('now') WHERE id=?", (dl["id"],))

        ctx = json.loads(dl.get("context_json") or "{}")
        videos = find_video_files(local_path)
        if not videos:
            return False, "No playable video files found in completed download"

        mode = str(self.settings.get("import.mode", "hardlink") or "hardlink")
        min_free = float(self.settings.get("import.min_free_gb", 5.0) or 0.0)
        scope = str(dl["kind"])
        tmdb_id = dl.get("tmdb_id")

        if scope == "movie":
            src = videos[0]
            logger.info(
                "Importing movie #%s from %s -> library %r (%s) using mode=%s",
                dl["id"],
                src,
                lib.get("name"),
                lib.get("root_path"),
                mode,
            )
            probe = await asyncio.to_thread(probe_file, str(src))
            with self.db.read() as conn:
                mv = (
                    conn.execute(
                        "SELECT * FROM movies WHERE tmdb_id=? AND library_id=? LIMIT 1",
                        (tmdb_id, lib["id"]),
                    ).fetchone()
                    if tmdb_id
                    else None
                )
            plan = plan_import(
                scope="movie",
                src_file=src,
                library=lib,
                title=(mv["title"] if mv else None) or ctx.get("title") or dl["release_title"],
                year=(mv["year"] if mv else None) or ctx.get("year"),
                tmdb_id=tmdb_id,
                imdb_id=(mv["imdb_id"] if mv else None) or ctx.get("imdb_id"),
                release_title=dl["release_title"],
                probe=probe,
                expected_duration_sec=float(mv["runtime_minutes"] * 60) if mv and mv["runtime_minutes"] else None,
                existing_path=mv["file_path"] if mv and mv["has_file"] else None,
                existing_quality=mv["quality_label"] if mv and mv["has_file"] else None,
                want_titles=ctx.get("want_titles"),
                locked=bool(mv["import_locked"]) if mv else False,
                force=bool(ctx.get("force_replace")),
            )
            res = await asyncio.to_thread(execute_import, plan, mode=mode, min_free_gb=min_free)
            if not res["ok"]:
                return False, res["error"]
            logger.info("Imported movie #%s via %s -> %s", dl["id"], res.get("mode"), res["dest_path"])
            self._record_imported_movie(lib, tmdb_id, ctx, res, probe)
            dest_final = res["dest_path"]
        else:
            # Single episode OR season pack
            show = self._ensure_show_row(lib, tmdb_id, ctx)
            if self.settings.get("import.rename_before_import", True) and not show.get("import_locked"):
                await asyncio.to_thread(self._rename_existing_show_files, show, lib)

            files_to_import = videos if scope == "season" else [videos[0]]
            logger.info(
                "Importing %d file(s) for %s #%s (%s) -> library %r (%s) using mode=%s",
                len(files_to_import),
                scope,
                dl["id"],
                show["title"],
                lib.get("name"),
                lib.get("root_path"),
                mode,
            )
            dest_final = ""
            imported_any = False
            last_err = ""
            for vf in files_to_import:
                parsed = parse_release(vf.name)
                s_num = parsed.get("season") if scope == "season" else (ctx.get("season_number") or parsed.get("season"))
                e_num = parsed.get("episode") if scope == "season" else (ctx.get("episode_number") or parsed.get("episode"))
                if s_num is None or e_num is None:
                    continue
                probe = await asyncio.to_thread(probe_file, str(vf))
                with self.db.read() as conn:
                    ep = conn.execute(
                        "SELECT * FROM episodes WHERE show_id=? AND season_number=? AND episode_number=?",
                        (show["id"], int(s_num), int(e_num)),
                    ).fetchone()
                plan = plan_import(
                    scope="episode",
                    src_file=vf,
                    library=lib,
                    title=show["title"],
                    year=show.get("year"),
                    tmdb_id=tmdb_id,
                    tvdb_id=show.get("tvdb_id"),
                    imdb_id=show.get("imdb_id"),
                    season=int(s_num),
                    episode=int(e_num),
                    absolute=(ep["absolute_number"] if ep else None) or ctx.get("absolute_number"),
                    episode_title=(ep["title"] if ep else "") or "",
                    air_date=(ep["air_date"] if ep else "") or ctx.get("air_date") or "",
                    release_title=vf.name if scope == "season" else dl["release_title"],
                    probe=probe,
                    existing_path=ep["file_path"] if ep and ep["has_file"] else None,
                    existing_quality=ep["quality_label"] if ep and ep["has_file"] else None,
                    want_titles=ctx.get("want_titles") or [show["title"]],
                    locked=bool(show.get("import_locked")),
                    force=bool(ctx.get("force_replace")),
                )
                res = await asyncio.to_thread(execute_import, plan, mode=mode, min_free_gb=min_free)
                if res["ok"]:
                    imported_any = True
                    dest_final = res["dest_path"]
                    logger.info(
                        "Imported %s S%02dE%02d via %s -> %s",
                        show["title"],
                        int(s_num),
                        int(e_num),
                        res.get("mode"),
                        res["dest_path"],
                    )
                    self._record_imported_episode(show["id"], int(s_num), int(e_num), res, probe)
                else:
                    last_err = res["error"]
            if not imported_any:
                return False, last_err or "No episodes in release passed import checks"

        # Transition to seeding (or completed immediately if no seeding goals set)
        ratio_goal = float(self.settings.get("qbittorrent.seed_ratio_goal", 0.0) or 0.0)
        hours_goal = int(self.settings.get("qbittorrent.seed_time_goal_hours", 0) or 0)
        next_status = "seeding" if (ratio_goal > 0 or hours_goal > 0) else "completed"

        with self.db.write() as conn:
            conn.execute(
                "UPDATE downloads SET status=?, dest_path=?, progress=100.0, updated_at=datetime('now') WHERE id=?",
                (next_status, dest_final, dl["id"]),
            )
            wids = ctx.get("wishlist_ids") or ([dl["wishlist_id"]] if dl.get("wishlist_id") else [])
            for wid in wids:
                conn.execute(
                    "UPDATE wishlist SET status='completed', updated_at=datetime('now') WHERE id=?",
                    (int(wid),),
                )
            if dl.get("request_id"):
                conn.execute(
                    "UPDATE requests SET status='available', updated_at=datetime('now') WHERE id=?",
                    (int(dl["request_id"]),),
                )

        if lib.get("plex_section_key") and dest_final:
            try:
                await self.plex.refresh_section(str(lib["plex_section_key"]), path=str(Path(dest_final).parent))
            except Exception as exc:
                logger.warning("Plex refresh after import failed (import succeeded): %s", exc)

        self.events.publish("download:update", {"id": dl["id"], "status": next_status, "dest_path": dest_final})
        return True, ""

    def _record_imported_movie(
        self, lib: dict[str, Any], tmdb_id: int | None, ctx: dict[str, Any], res: dict[str, Any], probe: dict[str, Any] | None
    ) -> None:
        with self.db.write() as conn:
            existing = (
                conn.execute("SELECT id FROM movies WHERE tmdb_id=? AND library_id=? LIMIT 1", (tmdb_id, lib["id"])).fetchone()
                if tmdb_id
                else None
            )
            if existing:
                conn.execute(
                    """UPDATE movies SET has_file=1, file_path=?, resolution=?, quality_label=?,
                       size_bytes=?, media_info_json=?, updated_at=datetime('now') WHERE id=?""",
                    (
                        res["dest_path"],
                        res.get("resolution"),
                        res.get("quality_label"),
                        res["size_bytes"],
                        json.dumps(probe or {}),
                        existing["id"],
                    ),
                )
            else:
                conn.execute(
                    """INSERT INTO movies
                       (tmdb_id, imdb_id, library_id, title, year, has_file, file_path,
                        resolution, quality_label, size_bytes, media_info_json)
                       VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)""",
                    (
                        tmdb_id,
                        ctx.get("imdb_id"),
                        lib["id"],
                        ctx.get("title") or "Unknown",
                        ctx.get("year"),
                        res["dest_path"],
                        res.get("resolution"),
                        res.get("quality_label"),
                        res["size_bytes"],
                        json.dumps(probe or {}),
                    ),
                )

    def _ensure_show_row(self, lib: dict[str, Any], tmdb_id: int | None, ctx: dict[str, Any]) -> dict[str, Any]:
        with self.db.write() as conn:
            row = (
                conn.execute("SELECT * FROM shows WHERE tmdb_id=? AND library_id=? LIMIT 1", (tmdb_id, lib["id"])).fetchone()
                if tmdb_id
                else None
            )
            if row:
                return dict(row)
            cur = conn.execute(
                """INSERT INTO shows (tmdb_id, tvdb_id, imdb_id, library_id, title, year, series_type)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    tmdb_id,
                    ctx.get("tvdb_id"),
                    ctx.get("imdb_id"),
                    lib["id"],
                    ctx.get("title") or "Unknown",
                    ctx.get("year"),
                    lib.get("series_type") or "standard",
                ),
            )
            new_row = conn.execute("SELECT * FROM shows WHERE id=?", (int(cur.lastrowid),)).fetchone()
            return dict(new_row)

    def _record_imported_episode(
        self, show_id: int, season: int, episode: int, res: dict[str, Any], probe: dict[str, Any] | None
    ) -> None:
        with self.db.write() as conn:
            conn.execute(
                """INSERT INTO episodes
                   (show_id, season_number, episode_number, has_file, file_path,
                    resolution, quality_label, size_bytes, media_info_json)
                   VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?)
                   ON CONFLICT(show_id, season_number, episode_number) DO UPDATE SET
                       has_file=1, file_path=excluded.file_path, resolution=excluded.resolution,
                       quality_label=excluded.quality_label, size_bytes=excluded.size_bytes,
                       media_info_json=excluded.media_info_json, updated_at=datetime('now')""",
                (
                    show_id,
                    season,
                    episode,
                    res["dest_path"],
                    res.get("resolution"),
                    res.get("quality_label"),
                    res["size_bytes"],
                    json.dumps(probe or {}),
                ),
            )

    def _rename_existing_show_files(self, show: dict[str, Any], lib: dict[str, Any]) -> None:
        """Bring owned episodes up to the library's current naming template before importing."""
        if not lib.get("root_path"):
            return
        with self.db.read() as conn:
            eps = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM episodes WHERE show_id=? AND has_file=1 AND file_path IS NOT NULL",
                    (show["id"],),
                ).fetchall()
            ]
        for ep in eps:
            old = Path(str(ep["file_path"]))
            if not old.is_file():
                continue
            tokens = build_episode_tokens(
                series_title=show["title"],
                series_year=show.get("year"),
                season=int(ep["season_number"]),
                episode=int(ep["episode_number"]),
                episode_title=ep.get("title") or "",
                absolute=ep.get("absolute_number"),
                air_date=ep.get("air_date") or "",
                tmdb_id=show.get("tmdb_id"),
                tvdb_id=show.get("tvdb_id"),
                imdb_id=show.get("imdb_id"),
                quality_label=ep.get("quality_label") or "",
                colon_mode=str(lib.get("colon_replacement") or "smart"),
            )
            target = render_episode_path(
                str(lib["root_path"]),
                old.suffix,
                tokens,
                folder_template=str(lib.get("folder_template") or ""),
                season_template=str(lib.get("season_folder_template") or ""),
                file_template=str(lib.get("naming_template") or ""),
                series_type=str(lib.get("series_type") or "standard"),
                colon_mode=str(lib.get("colon_replacement") or "smart"),
            )
            if target != old and not target.exists():
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(old, target)
                    with self.db.write() as conn:
                        conn.execute(
                            "UPDATE episodes SET file_path=?, updated_at=datetime('now') WHERE id=?",
                            (str(target), ep["id"]),
                        )
                except OSError:
                    continue

    async def _check_seeding_done(self, dl: dict[str, Any], t: dict[str, Any] | None) -> bool:
        if t is None:
            with self.db.write() as conn:
                conn.execute("UPDATE downloads SET status='completed', updated_at=datetime('now') WHERE id=?", (dl["id"],))
            return True
        ratio_goal = float(self.settings.get("qbittorrent.seed_ratio_goal", 0.0) or 0.0)
        hours_goal = int(self.settings.get("qbittorrent.seed_time_goal_hours", 0) or 0)
        hit_ratio = ratio_goal > 0 and float(t.get("ratio") or 0.0) >= ratio_goal
        hit_time = hours_goal > 0 and int(t.get("seeding_time") or 0) >= hours_goal * 3600
        if hit_ratio or hit_time:
            del_data = bool(self.settings.get("qbittorrent.seed_remove_data", True))
            await self.qbit.remove_torrent(t["hash"], delete_files=del_data)
            with self.db.write() as conn:
                conn.execute("UPDATE downloads SET status='completed', updated_at=datetime('now') WHERE id=?", (dl["id"],))
            self.events.publish("download:update", {"id": dl["id"], "status": "completed"})
            return True
        return False

    async def _fail_download(self, dl: dict[str, Any], error: str, *, blocklist: bool) -> None:
        self.settle.forget(str(dl["id"]))
        with self.db.write() as conn:
            conn.execute(
                "UPDATE downloads SET status='failed', error=?, updated_at=datetime('now') WHERE id=?",
                (error, dl["id"]),
            )
            if blocklist:
                conn.execute(
                    """INSERT INTO release_blocklist (kind, tmdb_id, release_title, qbit_hash, reason)
                       VALUES (?, ?, ?, ?, ?)""",
                    (dl["kind"], dl.get("tmdb_id"), dl["release_title"], dl.get("qbit_hash"), error),
                )
            # Re-open wishlist row so next drain retries another release
            ctx = json.loads(dl.get("context_json") or "{}")
            wids = ctx.get("wishlist_ids") or ([dl["wishlist_id"]] if dl.get("wishlist_id") else [])
            for wid in wids:
                conn.execute(
                    "UPDATE wishlist SET status='wanted', note=?, updated_at=datetime('now') WHERE id=? AND status='grabbed'",
                    (error[:200], int(wid)),
                )
        self.events.publish("download:update", {"id": dl["id"], "status": "failed", "error": error})
