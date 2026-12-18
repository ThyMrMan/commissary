"""Library browsing, per-title overrides, TVDB numbering sync, and file renaming."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from backend.auth import CurrentUser, require_admin, require_user
from backend.domain.naming import (
    build_episode_tokens,
    build_movie_tokens,
    render_episode_path,
    render_movie_path,
)
from backend.domain.season_packs import VALID_PACK_PREFS

router = APIRouter(prefix="/api/library", tags=["library"])


class TitleOverrideBody(BaseModel):
    library_id: int | None = None
    quality_profile_id: int | None = None
    pack_preference: str = "auto"
    series_type: str | None = None
    numbering_source: str | None = None
    release_group_allow: list[str] = []
    release_group_block: list[str] = []
    manual_aliases: list[str] = []
    import_locked: bool = False


@router.get("/movies")
async def list_movies(
    request: Request,
    library_id: int | None = Query(None),
    q: str = Query(""),
    _user: CurrentUser = Depends(require_user),
):
    sql = """SELECT m.*, l.name AS library_name FROM movies m
             LEFT JOIN libraries l ON l.id = m.library_id WHERE 1=1"""
    params: list[Any] = []
    if library_id is not None:
        sql += " AND m.library_id = ?"
        params.append(library_id)
    if q.strip():
        sql += " AND LOWER(m.title) LIKE ?"
        params.append(f"%{q.strip().lower()}%")
    sql += " ORDER BY m.title COLLATE NOCASE ASC"
    with request.app.state.db.read() as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    return {"movies": rows}


@router.get("/shows")
async def list_shows(
    request: Request,
    library_id: int | None = Query(None),
    q: str = Query(""),
    _user: CurrentUser = Depends(require_user),
):
    sql = """SELECT s.*, l.name AS library_name,
             (SELECT COUNT(*) FROM episodes e WHERE e.show_id = s.id AND e.has_file = 1) AS owned_episodes,
             (SELECT COUNT(*) FROM episodes e WHERE e.show_id = s.id) AS total_episodes
             FROM shows s
             LEFT JOIN libraries l ON l.id = s.library_id WHERE 1=1"""
    params: list[Any] = []
    if library_id is not None:
        sql += " AND s.library_id = ?"
        params.append(library_id)
    if q.strip():
        sql += " AND LOWER(s.title) LIKE ?"
        params.append(f"%{q.strip().lower()}%")
    sql += " ORDER BY s.title COLLATE NOCASE ASC"
    with request.app.state.db.read() as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    return {"shows": rows}


@router.get("/shows/{show_id}")
async def get_show_detail(show_id: int, request: Request, _user: CurrentUser = Depends(require_user)):
    with request.app.state.db.read() as conn:
        show = conn.execute("SELECT * FROM shows WHERE id = ?", (show_id,)).fetchone()
        if not show:
            raise HTTPException(status_code=404, detail="Show not found")
        eps = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM episodes WHERE show_id = ? ORDER BY season_number ASC, episode_number ASC",
                (show_id,),
            ).fetchall()
        ]
        ovr = (
            conn.execute(
                "SELECT * FROM title_overrides WHERE kind='show' AND tmdb_id=?",
                (show["tmdb_id"],),
            ).fetchone()
            if show["tmdb_id"]
            else None
        )
    return {"show": dict(show), "episodes": eps, "overrides": dict(ovr) if ovr else None}


@router.put("/overrides/{kind}/{tmdb_id}")
async def save_title_overrides(
    kind: str,
    tmdb_id: int,
    body: TitleOverrideBody,
    request: Request,
    _admin: CurrentUser = Depends(require_admin),
):
    if kind not in ("movie", "show"):
        raise HTTPException(status_code=400, detail="kind must be 'movie' or 'show'")
    if body.pack_preference not in VALID_PACK_PREFS:
        raise HTTPException(status_code=400, detail=f"pack_preference must be one of {VALID_PACK_PREFS}")
    if body.numbering_source not in (None, "", "tmdb", "tvdb"):
        raise HTTPException(status_code=400, detail="numbering_source must be 'tmdb' or 'tvdb'")

    with request.app.state.db.write() as conn:
        conn.execute(
            """INSERT INTO title_overrides
               (kind, tmdb_id, library_id, quality_profile_id, pack_preference, series_type,
                numbering_source, release_group_allow_json, release_group_block_json,
                manual_aliases_json, import_locked, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
               ON CONFLICT(kind, tmdb_id) DO UPDATE SET
                   library_id = excluded.library_id,
                   quality_profile_id = excluded.quality_profile_id,
                   pack_preference = excluded.pack_preference,
                   series_type = excluded.series_type,
                   numbering_source = excluded.numbering_source,
                   release_group_allow_json = excluded.release_group_allow_json,
                   release_group_block_json = excluded.release_group_block_json,
                   manual_aliases_json = excluded.manual_aliases_json,
                   import_locked = excluded.import_locked,
                   updated_at = datetime('now')""",
            (
                kind,
                tmdb_id,
                body.library_id,
                body.quality_profile_id,
                body.pack_preference,
                body.series_type,
                body.numbering_source or None,
                json.dumps(body.release_group_allow),
                json.dumps(body.release_group_block),
                json.dumps(body.manual_aliases),
                1 if body.import_locked else 0,
            ),
        )
        # Mirror lock & numbering source onto owned show/movie rows
        if kind == "movie":
            conn.execute(
                "UPDATE movies SET import_locked=?, updated_at=datetime('now') WHERE tmdb_id=?",
                (1 if body.import_locked else 0, tmdb_id),
            )
        else:
            conn.execute(
                """UPDATE shows SET import_locked=?,
                   series_type=COALESCE(?, series_type),
                   numbering_source=COALESCE(?, numbering_source),
                   updated_at=datetime('now') WHERE tmdb_id=?""",
                (1 if body.import_locked else 0, body.series_type, body.numbering_source or None, tmdb_id),
            )
    return {"ok": True}


class ShowMonitorBody(BaseModel):
    monitored: bool


@router.patch("/shows/{show_id}/monitor")
async def set_show_monitored(
    show_id: int,
    body: ShowMonitorBody,
    request: Request,
    _admin: CurrentUser = Depends(require_admin),
):
    with request.app.state.db.write() as conn:
        cur = conn.execute(
            "UPDATE shows SET monitored=?, updated_at=datetime('now') WHERE id=?",
            (1 if body.monitored else 0, show_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Show not found")
    return {"ok": True, "monitored": body.monitored}


@router.post("/shows/{show_id}/sync-tvdb")
async def sync_show_tvdb(
    show_id: int, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    tvdb = request.app.state.tvdb
    if not tvdb.configured:
        raise HTTPException(status_code=400, detail="TVDB API key is not configured in Settings")
    with request.app.state.db.read() as conn:
        show = conn.execute("SELECT * FROM shows WHERE id = ?", (show_id,)).fetchone()
    if not show:
        raise HTTPException(status_code=404, detail="Show not found")
    tvdb_id = show["tvdb_id"]
    if not tvdb_id and show["tmdb_id"] and request.app.state.tmdb.configured:
        details = await request.app.state.tmdb.show_details(int(show["tmdb_id"]))
        tvdb_id = details.get("tvdb_id")
        if tvdb_id:
            with request.app.state.db.write() as conn:
                conn.execute("UPDATE shows SET tvdb_id=? WHERE id=?", (int(tvdb_id), show_id))
    if not tvdb_id:
        raise HTTPException(status_code=400, detail="Show has no TVDB ID")
    updated = await tvdb.sync_show_numbering(show_id, int(tvdb_id))
    return {"ok": True, "tvdb_id": tvdb_id, "episodes_synced": updated}


def _compute_show_renames(db, show_id: int) -> list[dict[str, Any]]:
    with db.read() as conn:
        show = conn.execute("SELECT * FROM shows WHERE id=?", (show_id,)).fetchone()
        if not show:
            raise HTTPException(status_code=404, detail="Show not found")
        lib = (
            conn.execute("SELECT * FROM libraries WHERE id=?", (show["library_id"],)).fetchone()
            if show["library_id"]
            else None
        )
        if not lib or not lib["root_path"]:
            return []
        eps = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM episodes WHERE show_id=? AND has_file=1 AND file_path IS NOT NULL ORDER BY season_number, episode_number",
                (show_id,),
            ).fetchall()
        ]
    plan = []
    for ep in eps:
        old = Path(str(ep["file_path"]))
        tokens = build_episode_tokens(
            series_title=show["title"],
            series_year=show["year"],
            season=int(ep["season_number"]),
            episode=int(ep["episode_number"]),
            episode_title=ep.get("title") or "",
            absolute=ep.get("absolute_number"),
            air_date=ep.get("air_date") or "",
            tmdb_id=show["tmdb_id"],
            tvdb_id=show["tvdb_id"],
            imdb_id=show["imdb_id"],
            quality_label=ep.get("quality_label") or "",
            colon_mode=str(lib["colon_replacement"] or "smart"),
        )
        target = render_episode_path(
            str(lib["root_path"]),
            old.suffix or ".mkv",
            tokens,
            folder_template=str(lib["folder_template"] or ""),
            season_template=str(lib["season_folder_template"] or ""),
            file_template=str(lib["naming_template"] or ""),
            series_type=str(show["series_type"] or lib["series_type"] or "standard"),
            colon_mode=str(lib["colon_replacement"] or "smart"),
        )
        if str(target) != str(old):
            plan.append({"episode_id": ep["id"], "from": str(old), "to": str(target)})
    return plan


class MoveLibraryBody(BaseModel):
    target_library_id: int
    move_files: bool = True


def _safe_move_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError:
        shutil.copy2(src, dst)
        if dst.stat().st_size != src.stat().st_size:
            dst.unlink(missing_ok=True)
            raise OSError("Cross-device copy size mismatch") from None
        src.unlink()


def _prune_empty_parents(start: Path, stop_at: Path | None) -> None:
    cur = start
    stop = stop_at.resolve() if stop_at else None
    for _ in range(3):
        try:
            if stop and cur.resolve() == stop:
                break
            if cur.is_dir() and not any(cur.iterdir()):
                cur.rmdir()
                cur = cur.parent
            else:
                break
        except OSError:
            break


@router.get("/movies/{movie_id}")
async def get_movie_detail(movie_id: int, request: Request, _user: CurrentUser = Depends(require_user)):
    with request.app.state.db.read() as conn:
        mv = conn.execute(
            """SELECT m.*, l.name AS library_name FROM movies m
               LEFT JOIN libraries l ON l.id = m.library_id WHERE m.id = ?""",
            (movie_id,),
        ).fetchone()
        if not mv:
            raise HTTPException(status_code=404, detail="Movie not found")
        ovr = (
            conn.execute(
                "SELECT * FROM title_overrides WHERE kind='movie' AND tmdb_id=?",
                (mv["tmdb_id"],),
            ).fetchone()
            if mv["tmdb_id"]
            else None
        )
    return {"movie": dict(mv), "overrides": dict(ovr) if ovr else None}


@router.post("/movies/{movie_id}/move")
async def move_movie_library(
    movie_id: int,
    body: MoveLibraryBody,
    request: Request,
    _admin: CurrentUser = Depends(require_admin),
):
    db = request.app.state.db
    with db.read() as conn:
        mv = conn.execute("SELECT * FROM movies WHERE id = ?", (movie_id,)).fetchone()
        if not mv:
            raise HTTPException(status_code=404, detail="Movie not found")
        old_lib = (
            conn.execute("SELECT * FROM libraries WHERE id = ?", (mv["library_id"],)).fetchone()
            if mv["library_id"]
            else None
        )
        new_lib = conn.execute("SELECT * FROM libraries WHERE id = ?", (body.target_library_id,)).fetchone()
        if not new_lib or new_lib["kind"] != "movie":
            raise HTTPException(status_code=400, detail="Target library must be a movie library")

    moved = 0
    skipped_missing = 0
    errors: list[str] = []
    new_file_path = mv["file_path"]

    if body.move_files and mv["file_path"] and new_lib["root_path"]:
        src = Path(str(mv["file_path"]))
        if src.is_file():
            tokens = build_movie_tokens(
                title=mv["title"],
                year=mv["year"],
                tmdb_id=mv["tmdb_id"],
                imdb_id=mv["imdb_id"],
                quality_label=mv["quality_label"] or "",
                colon_mode=str(new_lib["colon_replacement"] or "smart"),
            )
            dst = render_movie_path(
                str(new_lib["root_path"]),
                src.suffix or ".mkv",
                tokens,
                folder_template=str(new_lib["folder_template"] or ""),
                file_template=str(new_lib["naming_template"] or ""),
                colon_mode=str(new_lib["colon_replacement"] or "smart"),
            )
            if str(dst) != str(src):
                try:
                    _safe_move_file(src, dst)
                    _prune_empty_parents(src.parent, Path(old_lib["root_path"]) if old_lib and old_lib["root_path"] else None)
                    new_file_path = str(dst)
                    moved = 1
                except OSError as exc:
                    errors.append(str(exc))
        else:
            skipped_missing = 1

    with db.write() as conn:
        conn.execute(
            "UPDATE movies SET library_id=?, file_path=?, updated_at=datetime('now') WHERE id=?",
            (new_lib["id"], new_file_path, movie_id),
        )
        if mv["tmdb_id"]:
            conn.execute(
                """INSERT INTO title_overrides (kind, tmdb_id, library_id, updated_at)
                   VALUES ('movie', ?, ?, datetime('now'))
                   ON CONFLICT(kind, tmdb_id) DO UPDATE SET library_id=excluded.library_id, updated_at=datetime('now')""",
                (mv["tmdb_id"], new_lib["id"]),
            )

    plex = request.app.state.plex
    if old_lib and old_lib["plex_section_key"]:
        await plex.refresh_section(str(old_lib["plex_section_key"]))
    if new_lib["plex_section_key"]:
        await plex.refresh_section(str(new_lib["plex_section_key"]))

    return {
        "ok": True,
        "target_library": new_lib["name"],
        "moved_files": moved,
        "skipped_missing": skipped_missing,
        "errors": errors,
    }


@router.post("/shows/{show_id}/move")
async def move_show_library(
    show_id: int,
    body: MoveLibraryBody,
    request: Request,
    _admin: CurrentUser = Depends(require_admin),
):
    db = request.app.state.db
    with db.read() as conn:
        show = conn.execute("SELECT * FROM shows WHERE id = ?", (show_id,)).fetchone()
        if not show:
            raise HTTPException(status_code=404, detail="Show not found")
        old_lib = (
            conn.execute("SELECT * FROM libraries WHERE id = ?", (show["library_id"],)).fetchone()
            if show["library_id"]
            else None
        )
        new_lib = conn.execute("SELECT * FROM libraries WHERE id = ?", (body.target_library_id,)).fetchone()
        if not new_lib or new_lib["kind"] != "show":
            raise HTTPException(status_code=400, detail="Target library must be a TV/Anime library")
        eps = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM episodes WHERE show_id=? AND has_file=1 AND file_path IS NOT NULL",
                (show_id,),
            ).fetchall()
        ]

    moved = 0
    skipped_missing = 0
    errors: list[str] = []
    old_root = Path(old_lib["root_path"]) if old_lib and old_lib["root_path"] else None

    if body.move_files and new_lib["root_path"]:
        for ep in eps:
            src = Path(str(ep["file_path"]))
            if not src.is_file():
                skipped_missing += 1
                continue
            tokens = build_episode_tokens(
                series_title=show["title"],
                series_year=show["year"],
                season=int(ep["season_number"]),
                episode=int(ep["episode_number"]),
                episode_title=ep.get("title") or "",
                absolute=ep.get("absolute_number"),
                air_date=ep.get("air_date") or "",
                tmdb_id=show["tmdb_id"],
                tvdb_id=show["tvdb_id"],
                imdb_id=show["imdb_id"],
                quality_label=ep.get("quality_label") or "",
                colon_mode=str(new_lib["colon_replacement"] or "smart"),
            )
            dst = render_episode_path(
                str(new_lib["root_path"]),
                src.suffix or ".mkv",
                tokens,
                folder_template=str(new_lib["folder_template"] or ""),
                season_template=str(new_lib["season_folder_template"] or ""),
                file_template=str(new_lib["naming_template"] or ""),
                series_type=str(new_lib["series_type"] or "standard"),
                colon_mode=str(new_lib["colon_replacement"] or "smart"),
            )
            if str(dst) != str(src):
                try:
                    _safe_move_file(src, dst)
                    _prune_empty_parents(src.parent, old_root)
                    with db.write() as conn:
                        conn.execute(
                            "UPDATE episodes SET file_path=?, updated_at=datetime('now') WHERE id=?",
                            (str(dst), ep["id"]),
                        )
                    moved += 1
                except OSError as exc:
                    errors.append(f"{src.name}: {exc}")

    with db.write() as conn:
        conn.execute(
            "UPDATE shows SET library_id=?, series_type=?, updated_at=datetime('now') WHERE id=?",
            (new_lib["id"], new_lib["series_type"], show_id),
        )
        if show["tmdb_id"]:
            conn.execute(
                """INSERT INTO title_overrides (kind, tmdb_id, library_id, series_type, updated_at)
                   VALUES ('show', ?, ?, ?, datetime('now'))
                   ON CONFLICT(kind, tmdb_id) DO UPDATE SET
                       library_id=excluded.library_id,
                       series_type=excluded.series_type,
                       updated_at=datetime('now')""",
                (show["tmdb_id"], new_lib["id"], new_lib["series_type"]),
            )

    plex = request.app.state.plex
    if old_lib and old_lib["plex_section_key"]:
        await plex.refresh_section(str(old_lib["plex_section_key"]))
    if new_lib["plex_section_key"]:
        await plex.refresh_section(str(new_lib["plex_section_key"]))

    return {
        "ok": True,
        "target_library": new_lib["name"],
        "moved_files": moved,
        "skipped_missing": skipped_missing,
        "errors": errors,
    }


@router.post("/shows/{show_id}/rename-preview")
async def preview_show_rename(
    show_id: int, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    return {"changes": _compute_show_renames(request.app.state.db, show_id)}


@router.post("/shows/{show_id}/rename")
async def apply_show_rename(
    show_id: int, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    changes = _compute_show_renames(request.app.state.db, show_id)
    renamed = 0
    errors: list[str] = []
    for ch in changes:
        src, dst = Path(ch["from"]), Path(ch["to"])
        if not src.is_file():
            errors.append(f"Missing: {src}")
            continue
        if dst.exists():
            errors.append(f"Destination exists: {dst}")
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(src, dst)
            with request.app.state.db.write() as conn:
                conn.execute("UPDATE episodes SET file_path=?, updated_at=datetime('now') WHERE id=?", (str(dst), ch["episode_id"]))
            renamed += 1
        except OSError as exc:
            errors.append(f"{src.name}: {exc}")
    return {"renamed": renamed, "errors": errors}
