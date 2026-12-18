"""Pure import planner and atomic hardlink/move/copy file placer."""

from __future__ import annotations

import logging
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

from backend.domain.naming import (
    build_episode_tokens,
    build_movie_tokens,
    render_episode_path,
    render_movie_path,
)
from backend.domain.quality import quality_label, rank_of, validate_scope
from backend.domain.release_parse import is_sample_file, is_video_file, parse_release

logger = logging.getLogger("commissary.import")


def find_video_files(src_path: str) -> list[Path]:
    """Return all playable non-sample video files under src_path, largest first."""
    p = Path(src_path)
    if p.is_file():
        return [p] if is_video_file(p) and not is_sample_file(p) else []
    if not p.is_dir():
        return []
    found: list[Path] = []
    for root, _dirs, files in os.walk(p):
        for f in files:
            full = Path(root) / f
            if is_video_file(full) and not is_sample_file(full):
                found.append(full)
    found.sort(key=lambda fp: fp.stat().st_size if fp.exists() else 0, reverse=True)
    return found


def plan_import(
    *,
    scope: str,
    src_file: Path,
    library: dict[str, Any],
    title: str,
    year: int | None = None,
    tmdb_id: int | None = None,
    tvdb_id: int | None = None,
    imdb_id: str | None = None,
    season: int | None = None,
    episode: int | None = None,
    absolute: int | None = None,
    episode_title: str = "",
    air_date: str = "",
    release_title: str = "",
    probe: dict[str, Any] | None = None,
    expected_duration_sec: float | None = None,
    custom_formats: list[str] | None = None,
    existing_path: str | None = None,
    existing_quality: str | None = None,
    want_titles: list[str] | None = None,
    locked: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Decide whether to import, upgrade, or reject a video file."""
    if locked and not force:
        return {"action": "reject", "reason": "Title is import-locked"}

    parsed = parse_release(release_title or src_file.name)
    probe_res = (probe or {}).get("resolution")
    q_label = quality_label(parsed, probe_resolution=probe_res)

    if not force:
        if is_sample_file(src_file.name):
            return {"action": "reject", "reason": "Sample file rejected"}
        if probe and expected_duration_sec and expected_duration_sec > 300:
            dur = float(probe.get("duration_sec") or 0)
            if 0 < dur < expected_duration_sec * 0.45:
                return {
                    "action": "reject",
                    "reason": f"File too short ({dur / 60:.1f}m vs expected {expected_duration_sec / 60:.1f}m)",
                }
        scope_err = validate_scope(
            parsed,
            scope,
            want_title=want_titles or [title],
            want_year=year,
            want_season=season,
            want_episode=episode,
            want_date=air_date or None,
            want_absolute=absolute,
        )
        if scope_err:
            return {"action": "reject", "reason": scope_err}
        if existing_path and existing_quality and rank_of(q_label) <= rank_of(existing_quality):
            return {
                "action": "reject",
                "reason": f"Not an upgrade ({q_label} <= existing {existing_quality})",
            }

    ext = src_file.suffix or ".mkv"
    colon_mode = str(library.get("colon_replacement") or "smart")
    root_path = str(library.get("root_path") or "")
    if not root_path:
        return {"action": "reject", "reason": "Target library has no root_path configured"}

    if scope == "movie":
        tokens = build_movie_tokens(
            title=title,
            year=year,
            tmdb_id=tmdb_id,
            imdb_id=imdb_id,
            quality_label=q_label,
            release_group=str(parsed.get("release_group") or ""),
            edition=str(parsed.get("edition") or ""),
            custom_formats=custom_formats,
            media_info=probe,
        )
        dest = render_movie_path(
            root_path,
            ext,
            tokens,
            folder_template=str(library.get("folder_template") or ""),
            file_template=str(library.get("naming_template") or ""),
            colon_mode=colon_mode,
        )
    else:
        if season is None or episode is None:
            return {"action": "reject", "reason": "Missing season/episode numbers for episode import"}
        tokens = build_episode_tokens(
            series_title=title,
            series_year=year,
            season=int(season),
            episode=int(episode),
            episode_title=episode_title,
            absolute=absolute,
            air_date=air_date,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            imdb_id=imdb_id,
            quality_label=q_label,
            release_group=str(parsed.get("release_group") or ""),
            custom_formats=custom_formats,
            media_info=probe,
        )
        dest = render_episode_path(
            root_path,
            ext,
            tokens,
            folder_template=str(library.get("folder_template") or ""),
            season_template=str(library.get("season_folder_template") or ""),
            file_template=str(library.get("naming_template") or ""),
            series_type=str(library.get("series_type") or "standard"),
            colon_mode=colon_mode,
        )

    action = "upgrade" if existing_path else "import"
    return {
        "action": action,
        "src_path": str(src_file),
        "dest_path": str(dest),
        "replace_path": existing_path if existing_path and str(existing_path) != str(dest) else None,
        "quality_label": q_label,
        "resolution": probe_res or parsed.get("resolution"),
    }


def execute_import(
    plan: dict[str, Any],
    *,
    mode: str = "hardlink",
    min_free_gb: float = 0.0,
) -> dict[str, Any]:
    """Atomically place src_path at dest_path (hardlink -> copy fallback, or move), then clean up replaced copy."""
    if plan.get("action") not in ("import", "upgrade"):
        return {"ok": False, "error": plan.get("reason") or "Plan rejected"}

    src = Path(plan["src_path"])
    dest = Path(plan["dest_path"])
    if not src.is_file():
        return {"ok": False, "error": f"Source file missing: {src}"}

    tmp_dest = dest.with_name(f".{dest.name}.{uuid.uuid4().hex[:8]}.tmp")
    used_mode = mode
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if min_free_gb > 0:
            free_gb = shutil.disk_usage(dest.parent).free / (1024**3)
            if free_gb < min_free_gb:
                return {"ok": False, "error": f"Insufficient disk space ({free_gb:.1f} GB < {min_free_gb:.1f} GB)"}

        if mode == "hardlink":
            try:
                os.link(src, tmp_dest)
            except OSError as link_err:
                logger.warning(
                    "Hardlink %s -> %s failed (%s); falling back to copy (mount downloads & media under one shared Docker volume for instant hardlinks)",
                    src,
                    dest,
                    link_err,
                )
                shutil.copy2(src, tmp_dest)
                used_mode = "copy"
        elif mode == "move":
            try:
                os.replace(src, tmp_dest)
            except OSError as move_err:
                logger.warning(
                    "Atomic move %s -> %s failed (%s); falling back to copy+unlink",
                    src,
                    dest,
                    move_err,
                )
                shutil.copy2(src, tmp_dest)
                src.unlink(missing_ok=True)
        else:
            shutil.copy2(src, tmp_dest)

        # Size verify before committing atomic rename
        if src.exists() and used_mode != "move" and tmp_dest.stat().st_size != src.stat().st_size:
            raise OSError("Copied file size mismatch")

        os.replace(tmp_dest, dest)
    except Exception as exc:
        try:
            tmp_dest.unlink(missing_ok=True)
        except OSError:
            pass
        return {"ok": False, "error": f"Import failed ({dest.parent}): {exc}"}

    replace_path = plan.get("replace_path")
    if replace_path and Path(replace_path).exists() and Path(replace_path).resolve() != dest.resolve():
        try:
            Path(replace_path).unlink()
        except OSError:
            pass

    return {
        "ok": True,
        "dest_path": str(dest),
        "size_bytes": dest.stat().st_size,
        "mode": used_mode,
        "quality_label": plan.get("quality_label"),
        "resolution": plan.get("resolution"),
    }
