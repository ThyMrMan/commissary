"""Multi-user media request portal routes (create, approve, deny, auto-approve)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from backend.auth import CurrentUser, require_admin, require_user

router = APIRouter(prefix="/api/requests", tags=["requests"])


class CreateRequestBody(BaseModel):
    kind: str  # movie | show
    tmdb_id: int
    title: str
    year: int | None = None
    poster_url: str | None = None
    target_library_id: int | None = None
    seasons: list[int] = []
    note: str = ""


class ApproveBody(BaseModel):
    target_library_id: int | None = None
    admin_note: str = ""


class DenyBody(BaseModel):
    admin_note: str = ""


async def _populate_wishlist_for_request(
    request: Request,
    *,
    req_id: int,
    user_id: int,
    kind: str,
    tmdb_id: int,
    title: str,
    year: int | None,
    poster_url: str | None,
    target_library_id: int | None,
    seasons: list[int],
) -> int:
    db = request.app.state.db
    tmdb = request.app.state.tmdb
    added = 0

    if kind == "movie":
        with db.write() as conn:
            exists = conn.execute(
                "SELECT 1 FROM wishlist WHERE kind='movie' AND tmdb_id=? AND status IN ('wanted', 'grabbed', 'held')",
                (tmdb_id,),
            ).fetchone()
            if not exists:
                conn.execute(
                    """INSERT INTO wishlist
                       (kind, tmdb_id, target_library_id, title, year, poster_url,
                        requested_by_user_id, request_id, status)
                       VALUES ('movie', ?, ?, ?, ?, ?, ?, ?, 'wanted')""",
                    (tmdb_id, target_library_id, title, year, poster_url, user_id, req_id),
                )
                added = 1
        return added

    # TV/Anime: fetch requested seasons' episodes from TMDB (or default to all aired seasons > 0)
    season_nums = [int(s) for s in seasons if int(s) > 0]
    if not season_nums and tmdb.configured:
        try:
            details = await tmdb.show_details(tmdb_id)
            season_nums = [int(s["season_number"]) for s in details.get("seasons") or [] if int(s["season_number"]) > 0]
        except Exception:
            season_nums = [1]

    for s_num in season_nums:
        eps: list[dict[str, Any]] = []
        if tmdb.configured:
            try:
                eps = await tmdb.season_episodes(tmdb_id, s_num)
            except Exception:
                eps = []
        if not eps:
            eps = [{"season_number": s_num, "episode_number": 1, "air_date": ""}]
        with db.write() as conn:
            for ep in eps:
                exists = conn.execute(
                    """SELECT 1 FROM wishlist
                       WHERE kind='episode' AND tmdb_id=? AND season_number=? AND episode_number=?
                       AND status IN ('wanted', 'grabbed', 'held')""",
                    (tmdb_id, s_num, int(ep["episode_number"])),
                ).fetchone()
                if exists:
                    continue
                conn.execute(
                    """INSERT INTO wishlist
                       (kind, tmdb_id, target_library_id, title, year, poster_url,
                        season_number, episode_number, air_date, requested_by_user_id, request_id, status)
                       VALUES ('episode', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'wanted')""",
                    (
                        tmdb_id,
                        target_library_id,
                        title,
                        year,
                        poster_url,
                        s_num,
                        int(ep["episode_number"]),
                        ep.get("air_date") or "",
                        user_id,
                        req_id,
                    ),
                )
                added += 1
    return added


@router.get("")
async def list_requests(request: Request, user: CurrentUser = Depends(require_user)):
    with request.app.state.db.read() as conn:
        if user.is_admin:
            rows = conn.execute(
                """SELECT r.*, u.username AS requested_by, l.name AS target_library_name
                   FROM requests r
                   JOIN users u ON u.id = r.user_id
                   LEFT JOIN libraries l ON l.id = r.target_library_id
                   ORDER BY r.id DESC LIMIT 200"""
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT r.*, u.username AS requested_by, l.name AS target_library_name
                   FROM requests r
                   JOIN users u ON u.id = r.user_id
                   LEFT JOIN libraries l ON l.id = r.target_library_id
                   WHERE r.user_id = ? OR r.status = 'available'
                   ORDER BY r.id DESC LIMIT 200""",
                (user.id,),
            ).fetchall()
        req_ids = [int(r["id"]) for r in rows if r["kind"] == "show"]
        wl_seasons_map: dict[int, list[int]] = {}
        if req_ids:
            placeholders = ",".join("?" for _ in req_ids)
            for wr in conn.execute(
                f"""SELECT DISTINCT request_id, season_number
                    FROM wishlist
                    WHERE request_id IN ({placeholders}) AND season_number IS NOT NULL AND season_number > 0
                    ORDER BY season_number ASC""",
                req_ids,
            ).fetchall():
                wl_seasons_map.setdefault(int(wr["request_id"]), []).append(int(wr["season_number"]))
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["seasons"] = json.loads(d.pop("seasons_json", "[]") or "[]")
        except ValueError:
            d["seasons"] = []
        d["wishlist_seasons"] = wl_seasons_map.get(int(d["id"]), [])
        out.append(d)
    return {"requests": out}


@router.post("")
async def create_request(
    body: CreateRequestBody, request: Request, user: CurrentUser = Depends(require_user)
):
    if body.kind not in ("movie", "show"):
        raise HTTPException(status_code=400, detail="kind must be 'movie' or 'show'")

    auto = user.is_admin or user.auto_approve
    status = "approved" if auto else "pending"
    db = request.app.state.db
    with db.write() as conn:
        cur = conn.execute(
            """INSERT INTO requests
               (user_id, kind, tmdb_id, title, year, poster_url, target_library_id, seasons_json, status, note)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                user.id,
                body.kind,
                body.tmdb_id,
                body.title,
                body.year,
                body.poster_url,
                body.target_library_id,
                json.dumps(body.seasons),
                status,
                body.note.strip(),
            ),
        )
        req_id = int(cur.lastrowid)

    wishlist_added = 0
    if auto:
        wishlist_added = await _populate_wishlist_for_request(
            request,
            req_id=req_id,
            user_id=user.id,
            kind=body.kind,
            tmdb_id=body.tmdb_id,
            title=body.title,
            year=body.year,
            poster_url=body.poster_url,
            target_library_id=body.target_library_id,
            seasons=body.seasons,
        )
        request.app.state.scheduler.wake()

    request.app.state.events.publish("request:update", {"id": req_id, "status": status})
    return {"id": req_id, "status": status, "wishlist_added": wishlist_added}


@router.post("/{req_id}/approve")
async def approve_request(
    req_id: int, body: ApproveBody, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    db = request.app.state.db
    with db.read() as conn:
        row = conn.execute("SELECT * FROM requests WHERE id = ?", (req_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Request not found")
    d = dict(row)
    lib_id = body.target_library_id if body.target_library_id is not None else d.get("target_library_id")

    with db.write() as conn:
        conn.execute(
            "UPDATE requests SET status='approved', target_library_id=?, admin_note=?, updated_at=datetime('now') WHERE id=?",
            (lib_id, body.admin_note.strip(), req_id),
        )

    seasons = json.loads(d.get("seasons_json") or "[]")
    added = await _populate_wishlist_for_request(
        request,
        req_id=req_id,
        user_id=int(d["user_id"]),
        kind=str(d["kind"]),
        tmdb_id=int(d["tmdb_id"]),
        title=str(d["title"]),
        year=d.get("year"),
        poster_url=d.get("poster_url"),
        target_library_id=lib_id,
        seasons=seasons,
    )
    request.app.state.scheduler.wake()
    request.app.state.events.publish("request:update", {"id": req_id, "status": "approved"})
    return {"ok": True, "status": "approved", "wishlist_added": added}


@router.post("/{req_id}/deny")
async def deny_request(
    req_id: int, body: DenyBody, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    with request.app.state.db.write() as conn:
        cur = conn.execute(
            "UPDATE requests SET status='denied', admin_note=?, updated_at=datetime('now') WHERE id=?",
            (body.admin_note.strip(), req_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Request not found")
    request.app.state.events.publish("request:update", {"id": req_id, "status": "denied"})
    return {"ok": True, "status": "denied"}


@router.delete("/{req_id}")
async def delete_request(req_id: int, request: Request, user: CurrentUser = Depends(require_user)):
    with request.app.state.db.read() as conn:
        row = conn.execute("SELECT user_id FROM requests WHERE id=?", (req_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Request not found")
    if not user.is_admin and int(row["user_id"]) != user.id:
        raise HTTPException(status_code=403, detail="Cannot delete another user's request")
    with request.app.state.db.write() as conn:
        conn.execute("DELETE FROM requests WHERE id=?", (req_id,))
    return {"ok": True}
