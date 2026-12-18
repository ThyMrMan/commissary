"""TMDB discovery, multi-search, and enriched title details."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from backend.auth import CurrentUser, require_user

router = APIRouter(prefix="/api/discover", tags=["discover"])


def _annotate_cards(db, cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not cards:
        return []
    with db.read() as conn:
        owned_movies = {
            int(r["tmdb_id"])
            for r in conn.execute("SELECT DISTINCT tmdb_id FROM movies WHERE tmdb_id IS NOT NULL AND has_file=1").fetchall()
        }
        owned_shows = {
            int(r["tmdb_id"])
            for r in conn.execute("SELECT DISTINCT tmdb_id FROM shows WHERE tmdb_id IS NOT NULL").fetchall()
        }
        req_map = {
            (str(r["kind"]), int(r["tmdb_id"])): str(r["status"])
            for r in conn.execute("SELECT kind, tmdb_id, status FROM requests WHERE status != 'denied'").fetchall()
        }
        wish_set = {
            ("movie" if r["kind"] == "movie" else "show", int(r["tmdb_id"]))
            for r in conn.execute("SELECT DISTINCT kind, tmdb_id FROM wishlist WHERE status IN ('wanted', 'grabbed', 'held')").fetchall()
        }

    out = []
    for c in cards:
        kind = c["kind"]
        tid = int(c["tmdb_id"])
        owned = tid in (owned_movies if kind == "movie" else owned_shows)
        req_status = req_map.get((kind, tid))
        out.append(
            {
                **c,
                "owned": owned,
                "request_status": req_status,
                "in_wishlist": (kind, tid) in wish_set,
            }
        )
    return out


@router.get("/trending")
async def discover_trending(
    request: Request,
    media_type: str = Query("all"),
    _user: CurrentUser = Depends(require_user),
):
    tmdb = request.app.state.tmdb
    if not tmdb.configured:
        return {"items": [], "tmdb_configured": False}
    cards = await tmdb.trending(media_type=media_type)
    return {"items": _annotate_cards(request.app.state.db, cards), "tmdb_configured": True}


@router.get("/search")
async def discover_search(
    request: Request,
    q: str = Query(..., min_length=1),
    _user: CurrentUser = Depends(require_user),
):
    tmdb = request.app.state.tmdb
    if not tmdb.configured:
        raise HTTPException(status_code=400, detail="TMDB API key is not configured in Settings")
    cards = await tmdb.search_multi(q, max_pages=2)
    return {"items": _annotate_cards(request.app.state.db, cards)}


@router.get("/movie/{tmdb_id}")
async def discover_movie_detail(
    tmdb_id: int, request: Request, _user: CurrentUser = Depends(require_user)
):
    tmdb = request.app.state.tmdb
    if not tmdb.configured:
        raise HTTPException(status_code=400, detail="TMDB API key is not configured")
    details = await tmdb.movie_details(tmdb_id)
    with request.app.state.db.read() as conn:
        owned = [
            dict(r)
            for r in conn.execute("SELECT * FROM movies WHERE tmdb_id = ?", (tmdb_id,)).fetchall()
        ]
        ovr = conn.execute(
            "SELECT * FROM title_overrides WHERE kind='movie' AND tmdb_id=?", (tmdb_id,)
        ).fetchone()
        reqs = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM requests WHERE kind='movie' AND tmdb_id=? ORDER BY id DESC", (tmdb_id,)
            ).fetchall()
        ]
    return {
        **details,
        "owned_rows": owned,
        "overrides": dict(ovr) if ovr else None,
        "requests": reqs,
    }


@router.get("/show/{tmdb_id}")
async def discover_show_detail(
    tmdb_id: int, request: Request, _user: CurrentUser = Depends(require_user)
):
    tmdb = request.app.state.tmdb
    if not tmdb.configured:
        raise HTTPException(status_code=400, detail="TMDB API key is not configured")
    details = await tmdb.show_details(tmdb_id)
    with request.app.state.db.read() as conn:
        owned = [
            dict(r)
            for r in conn.execute("SELECT * FROM shows WHERE tmdb_id = ?", (tmdb_id,)).fetchall()
        ]
        ovr = conn.execute(
            "SELECT * FROM title_overrides WHERE kind='show' AND tmdb_id=?", (tmdb_id,)
        ).fetchone()
        reqs = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM requests WHERE kind='show' AND tmdb_id=? ORDER BY id DESC", (tmdb_id,)
            ).fetchall()
        ]
    return {
        **details,
        "owned_rows": owned,
        "overrides": dict(ovr) if ovr else None,
        "requests": reqs,
    }
