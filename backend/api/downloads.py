"""Wishlist, manual Prowlarr search, active downloads, manual folder import, and SSE events."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from backend.auth import CurrentUser, require_admin, require_user
from backend.domain.season_packs import under_active_pack
from backend.engine.acquisition import active_download_keys, enqueue_candidate, search_and_rank_for_item
from backend.engine.manual_import import (
    browse_directory,
    list_import_roots,
    preview_manual_import,
    run_manual_import,
)

router = APIRouter(tags=["downloads"])
logger = logging.getLogger("commissary.manual_import")
_BG_TASKS: set[asyncio.Task[Any]] = set()


class WishlistAddBody(BaseModel):
    kind: str  # movie | episode
    tmdb_id: int
    title: str
    year: int | None = None
    poster_url: str | None = None
    target_library_id: int | None = None
    season_number: int | None = None
    episode_number: int | None = None
    air_date: str | None = None


class ManualSearchBody(BaseModel):
    kind: str  # movie | episode | season
    tmdb_id: int
    title: str
    year: int | None = None
    season_number: int | None = None
    episode_number: int | None = None
    target_library_id: int | None = None


class GrabBody(BaseModel):
    scope: str  # movie | episode | season
    candidate: dict[str, Any]
    context: dict[str, Any]
    wishlist_id: int | None = None


class ManualImportPreviewBody(BaseModel):
    source_path: str
    scope: str  # movie | show
    library_id: int
    tmdb_id: int
    title: str
    year: int | None = None
    tvdb_id: int | None = None
    imdb_id: str | None = None
    season_override: int | None = None


class ManualImportExecuteBody(BaseModel):
    library_id: int
    items: list[dict[str, Any]]
    mode: str | None = None


@router.get("/api/wishlist")
async def list_wishlist(request: Request, _user: CurrentUser = Depends(require_user)):
    today = dt.date.today().isoformat()
    with request.app.state.db.read() as conn:
        rows = []
        for r in conn.execute(
            """SELECT w.*, l.name AS target_library_name
               FROM wishlist w LEFT JOIN libraries l ON l.id = w.target_library_id
               WHERE w.status != 'completed'
               ORDER BY w.created_at DESC"""
        ).fetchall():
            d = dict(r)
            air = str(d.get("air_date") or "")[:10]
            d["is_upcoming"] = bool(d["kind"] == "episode" and len(air) == 10 and air > today)
            rows.append(d)
    return {"items": rows}


@router.post("/api/wishlist")
async def add_wishlist(
    body: WishlistAddBody, request: Request, user: CurrentUser = Depends(require_admin)
):
    if body.kind not in ("movie", "episode"):
        raise HTTPException(status_code=400, detail="kind must be 'movie' or 'episode'")
    with request.app.state.db.write() as conn:
        cur = conn.execute(
            """INSERT INTO wishlist
               (kind, tmdb_id, target_library_id, title, year, poster_url,
                season_number, episode_number, air_date, requested_by_user_id, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'wanted')""",
            (
                body.kind,
                body.tmdb_id,
                body.target_library_id,
                body.title,
                body.year,
                body.poster_url,
                body.season_number,
                body.episode_number,
                body.air_date,
                user.id,
            ),
        )
        wid = int(cur.lastrowid)
    return {"id": wid}


@router.delete("/api/wishlist/{item_id}")
async def delete_wishlist(
    item_id: int, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    with request.app.state.db.write() as conn:
        conn.execute("DELETE FROM wishlist WHERE id = ?", (item_id,))
    return {"ok": True}


@router.post("/api/search/manual")
async def manual_search(
    body: ManualSearchBody, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    if not request.app.state.prowlarr.configured:
        raise HTTPException(status_code=400, detail="Prowlarr is not configured in Settings")
    ranked, ctx = await search_and_rank_for_item(
        request.app.state.db,
        request.app.state.settings,
        request.app.state.prowlarr,
        request.app.state.tmdb,
        body.model_dump(),
    )
    return {"candidates": ranked, "context": ctx}


@router.post("/api/downloads/grab")
async def grab_release(
    body: GrabBody, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    if not request.app.state.qbit.configured:
        raise HTTPException(status_code=400, detail="qBittorrent is not configured in Settings")
    ctx = dict(body.context or {})
    ctx.setdefault("source", "manual")
    res = await enqueue_candidate(
        request.app.state.db,
        request.app.state.settings,
        request.app.state.qbit,
        body.candidate,
        scope=body.scope,
        context=ctx,
        wishlist_id=body.wishlist_id,
    )
    if not res:
        raise HTTPException(status_code=502, detail="qBittorrent refused the torrent")
    request.app.state.scheduler.wake()
    request.app.state.events.publish("download:update", {"id": res["id"], "status": "downloading"})
    return res


@router.get("/api/downloads")
async def list_downloads(request: Request, _user: CurrentUser = Depends(require_user)):
    with request.app.state.db.read() as conn:
        rows = []
        for r in conn.execute(
            """SELECT d.*, l.name AS library_name
               FROM downloads d LEFT JOIN libraries l ON l.id = d.target_library_id
               ORDER BY d.id DESC LIMIT 200"""
        ).fetchall():
            d = dict(r)
            try:
                ctx = json.loads(d.get("context_json") or "{}")
            except ValueError:
                ctx = {}
            d["matched_title"] = ctx.get("title") or ""
            d["matched_season"] = ctx.get("season_number")
            d["matched_season_range"] = ctx.get("season_range")
            d["is_series_pack"] = bool(ctx.get("is_series_pack"))
            d["matched_episode"] = ctx.get("episode_number")
            d["source"] = ctx.get("source") or ""
            rows.append(d)
    return {"downloads": rows}


@router.post("/api/downloads/{dl_id}/retry")
async def retry_download_import(
    dl_id: int,
    request: Request,
    _admin: CurrentUser = Depends(require_admin),
):
    db = request.app.state.db
    with db.read() as conn:
        row = conn.execute("SELECT id, status FROM downloads WHERE id = ?", (dl_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Download not found")
    with db.write() as conn:
        conn.execute(
            "UPDATE downloads SET status='settling', error='', updated_at=datetime('now') WHERE id = ?",
            (dl_id,),
        )
    request.app.state.scheduler.wake()
    request.app.state.events.publish("download:update", {"id": dl_id, "status": "settling"})
    return {"ok": True, "status": "settling"}


@router.delete("/api/downloads/{dl_id}")
async def cancel_download(
    dl_id: int,
    request: Request,
    delete_files: bool = Query(True),
    _admin: CurrentUser = Depends(require_admin),
):
    db = request.app.state.db
    with db.read() as conn:
        row = conn.execute("SELECT * FROM downloads WHERE id = ?", (dl_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Download not found")
    if row["qbit_hash"] and request.app.state.qbit.configured:
        await request.app.state.qbit.remove_torrent(row["qbit_hash"], delete_files=delete_files)
    try:
        ctx = json.loads(row["context_json"] or "{}")
    except ValueError:
        ctx = {}
    wids = [int(w) for w in (ctx.get("wishlist_ids") or []) if w is not None]
    if row["wishlist_id"] is not None and int(row["wishlist_id"]) not in wids:
        wids.append(int(row["wishlist_id"]))
    with db.write() as conn:
        conn.execute("DELETE FROM downloads WHERE id = ?", (dl_id,))
    # Re-open any still-'grabbed' wishlist rows not covered by another active download
    if wids:
        remaining_active = active_download_keys(db)
        with db.write() as conn:
            for wid in wids:
                w = conn.execute(
                    "SELECT id, kind, tmdb_id, season_number, episode_number, status FROM wishlist WHERE id = ?",
                    (wid,),
                ).fetchone()
                if not w or w["status"] != "grabbed":
                    continue
                tid = str(w["tmdb_id"])
                still_covered = (
                    ("movie", tid) in remaining_active
                    if w["kind"] == "movie"
                    else (
                        ("episode", tid, w["season_number"], w["episode_number"]) in remaining_active
                        or under_active_pack(int(w["tmdb_id"]), w["season_number"], remaining_active)
                    )
                )
                if not still_covered:
                    conn.execute(
                        "UPDATE wishlist SET status='wanted', updated_at=datetime('now') WHERE id = ?",
                        (wid,),
                    )
    return {"ok": True}


# ── Manual Folder Importer ──────────────────────────────────────────────────


@router.get("/api/manual-import/roots")
async def manual_import_roots(request: Request, _admin: CurrentUser = Depends(require_admin)):
    return {"roots": list_import_roots(request.app.state.settings)}


@router.get("/api/manual-import/browse")
async def manual_import_browse(
    request: Request,
    path: str = Query(...),
    _admin: CurrentUser = Depends(require_admin),
):
    roots = list_import_roots(request.app.state.settings)
    try:
        return await asyncio.to_thread(browse_directory, path, roots)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/api/manual-import/preview")
async def manual_import_preview(
    body: ManualImportPreviewBody, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    try:
        items = await asyncio.to_thread(preview_manual_import, request.app.state.db, **body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"items": items}


@router.post("/api/manual-import/execute")
async def manual_import_execute(
    body: ManualImportExecuteBody, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    db = request.app.state.db
    settings = request.app.state.settings
    plex = request.app.state.plex
    events = request.app.state.events
    run_id = db.record_job_start("manual_import")
    events.publish("job:update", {"job": "manual_import", "status": "running"})

    async def _runner() -> dict[str, Any]:
        try:
            res = await run_manual_import(
                db,
                settings,
                plex,
                items=body.items,
                library_id=body.library_id,
                mode=body.mode,
            )
            summary = f"imported={res['imported']}, failed={res['failed']}"
            status = "completed" if res["failed"] == 0 or res["imported"] > 0 else "failed"
            db.record_job_finish(run_id, status, summary=summary, details=res)
            events.publish("job:update", {"job": "manual_import", "status": status, "summary": summary})
            return {"status": status, "job_run_id": run_id, **res}
        except Exception as exc:
            logger.exception("Manual import job #%s failed", run_id)
            db.record_job_finish(run_id, "failed", summary=str(exc))
            events.publish("job:update", {"job": "manual_import", "status": "failed", "summary": str(exc)})
            return {"status": "failed", "job_run_id": run_id, "imported": 0, "failed": len(body.items), "error": str(exc)}

    task = asyncio.create_task(_runner(), name=f"manual-import-{run_id}")
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)

    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=3.0)
    except TimeoutError:
        return {
            "status": "running",
            "job_run_id": run_id,
            "count": len(body.items),
            "message": f"Importing {len(body.items)} file(s) in the background — check Wishlist & Activity → Recent Jobs or Docker logs for completion.",
        }


# ── Live SSE Events ─────────────────────────────────────────────────────────


@router.get("/api/events")
async def sse_events(request: Request, _user: CurrentUser = Depends(require_user)):
    return StreamingResponse(
        request.app.state.events.subscribe(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
