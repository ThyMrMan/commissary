"""Manual folder/file importer: browse downloads, parse fansub/season folders, preview, and import."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any

from backend.clients.plex import PlexClient
from backend.config import SettingsStore
from backend.db import Database
from backend.domain.episode_numbering import map_absolute_to_season_episode
from backend.domain.importer import execute_import, find_video_files, plan_import
from backend.domain.mediainfo import probe_file
from backend.domain.release_parse import is_sample_file, is_video_file, parse_release

logger = logging.getLogger("commissary.manual_import")


def list_import_roots(settings: SettingsStore) -> list[str]:
    roots = settings.get("qbittorrent.download_paths", ["/downloads"]) or ["/downloads"]
    if isinstance(roots, str):
        roots = [r.strip() for r in roots.split(",") if r.strip()]
    return [str(r) for r in roots]


def browse_directory(path: str, allowed_roots: list[str]) -> dict[str, Any]:
    """List subdirectories and video files safely inside configured download roots."""
    target = Path(path).resolve()
    roots = [Path(r).resolve() for r in allowed_roots if r]
    if roots and not any(target == r or r in target.parents for r in roots):
        raise PermissionError("Path is outside configured download folders")
    if not target.exists():
        return {"path": str(target), "entries": []}

    entries: list[dict[str, Any]] = []
    for entry in sorted(os.scandir(target), key=lambda e: (not e.is_dir(), e.name.lower())):
        if entry.is_dir():
            entries.append({"name": entry.name, "path": entry.path, "is_dir": True, "size_bytes": 0})
        elif is_video_file(entry.name) and not is_sample_file(entry.name):
            st = entry.stat()
            parsed = parse_release(entry.name)
            entries.append(
                {
                    "name": entry.name,
                    "path": entry.path,
                    "is_dir": False,
                    "size_bytes": st.st_size,
                    "parsed": parsed,
                }
            )
    return {"path": str(target), "entries": entries}


def preview_manual_import(
    db: Database,
    *,
    source_path: str,
    scope: str,
    library_id: int,
    tmdb_id: int,
    title: str,
    year: int | None = None,
    tvdb_id: int | None = None,
    imdb_id: str | None = None,
    season_override: int | None = None,
) -> list[dict[str, Any]]:
    """Preview destination paths for a single file or whole folder (including fansub absolute numbering)."""
    with db.read() as conn:
        lib_row = conn.execute("SELECT * FROM libraries WHERE id = ?", (int(library_id),)).fetchone()
        if not lib_row:
            raise ValueError("Target library not found")
        lib = dict(lib_row)
        show_eps: list[dict[str, Any]] = []
        if scope != "movie":
            srow = conn.execute("SELECT id FROM shows WHERE tmdb_id = ? LIMIT 1", (int(tmdb_id),)).fetchone()
            if srow:
                show_eps = [
                    dict(e)
                    for e in conn.execute("SELECT * FROM episodes WHERE show_id = ?", (srow["id"],)).fetchall()
                ]

    files = find_video_files(source_path)
    previews: list[dict[str, Any]] = []
    for vf in files:
        parsed = parse_release(vf.name)
        s_num = season_override if season_override is not None else parsed.get("season")
        e_num = parsed.get("episode")
        abs_num = parsed.get("absolute")

        if scope != "movie" and (s_num is None or e_num is None) and abs_num is not None:
            mapped = map_absolute_to_season_episode(show_eps, int(abs_num))
            if mapped:
                s_num, e_num = mapped
            elif season_override is not None:
                s_num, e_num = int(season_override), int(abs_num)

        plan = plan_import(
            scope="movie" if scope == "movie" else "episode",
            src_file=vf,
            library=lib,
            title=title,
            year=year,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            imdb_id=imdb_id,
            season=s_num,
            episode=e_num,
            absolute=abs_num,
            release_title=vf.name,
            force=True,
        )
        previews.append(
            {
                "src_path": str(vf),
                "filename": vf.name,
                "size_bytes": vf.stat().st_size,
                "season": s_num,
                "episode": e_num,
                "absolute": abs_num,
                "plan": plan,
            }
        )
    return previews


async def run_manual_import(
    db: Database,
    settings: SettingsStore,
    plex: PlexClient,
    *,
    items: list[dict[str, Any]],
    library_id: int,
    mode: str | None = None,
) -> dict[str, Any]:
    """Execute a list of approved manual-import plans and trigger Plex section refresh."""
    use_mode = mode or str(settings.get("import.mode", "hardlink") or "hardlink")
    min_free = float(settings.get("import.min_free_gb", 5.0) or 0.0)
    with db.read() as conn:
        lib_row = conn.execute("SELECT * FROM libraries WHERE id = ?", (int(library_id),)).fetchone()
    lib = dict(lib_row) if lib_row else {}

    imported: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    refresh_dirs: set[str] = set()
    total = len(items)
    logger.info(
        "Starting manual import of %d file(s) -> library %r (%s) using mode=%s",
        total,
        lib.get("name"),
        lib.get("root_path"),
        use_mode,
    )

    for idx, item in enumerate(items, start=1):
        plan = dict(item.get("plan") or {})
        src_p = str(plan.get("src_path") or "")
        if src_p:
            probe = await asyncio.to_thread(probe_file, src_p)
            if probe and probe.get("resolution"):
                plan["resolution"] = probe["resolution"]
        res = await asyncio.to_thread(execute_import, plan, mode=use_mode, min_free_gb=min_free)
        if res["ok"]:
            imported.append(res)
            refresh_dirs.add(str(Path(res["dest_path"]).parent))
            logger.info(
                "Manual import [%d/%d] ok (%s): %s -> %s",
                idx,
                total,
                res.get("mode"),
                src_p,
                res["dest_path"],
            )
        else:
            logger.error("Manual import [%d/%d] failed: %s (%s)", idx, total, src_p, res["error"])
            failed.append({"src_path": src_p, "error": res["error"]})

    if lib.get("plex_section_key"):
        for d in refresh_dirs:
            try:
                await plex.refresh_section(str(lib["plex_section_key"]), path=d)
            except Exception as exc:
                logger.warning("Plex refresh after manual import failed: %s", exc)

    logger.info("Manual import complete: imported=%d, failed=%d", len(imported), len(failed))
    return {"imported": len(imported), "failed": len(failed), "results": imported, "errors": failed}
