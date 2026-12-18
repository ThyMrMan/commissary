"""Authentication, Plex OAuth PIN sign-in, and user management routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from backend.auth import (
    CurrentUser,
    authenticate_local,
    clear_session_cookie,
    count_users,
    create_local_user,
    get_current_user,
    list_users,
    require_admin,
    set_session_cookie,
    upsert_plex_user,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LocalAuthBody(BaseModel):
    username: str
    password: str


class PlexPinStartBody(BaseModel):
    forward_url: str = ""


class UserPatchBody(BaseModel):
    role: str | None = None
    auto_approve: bool | None = None


@router.get("/me")
async def auth_me(request: Request, user: CurrentUser | None = Depends(get_current_user)):
    db = request.app.state.db
    settings = request.app.state.settings
    return {
        "user": user.to_dict() if user else None,
        "needs_setup": count_users(db) == 0,
        "plex_enabled": bool(settings.get("plex.url") or settings.get("security.allow_plex_signup", True)),
    }


@router.post("/setup")
async def auth_setup(body: LocalAuthBody, request: Request, response: Response):
    db = request.app.state.db
    if count_users(db) > 0:
        raise HTTPException(status_code=400, detail="Initial admin already exists")
    try:
        user = create_local_user(db, body.username, body.password, role="admin", auto_approve=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    set_session_cookie(
        response,
        request.app.state.crypto,
        request.app.state.settings,
        user.id,
        is_https=request.url.scheme == "https",
    )
    return {"user": user.to_dict()}


@router.post("/login")
async def auth_login(body: LocalAuthBody, request: Request, response: Response):
    user = authenticate_local(request.app.state.db, body.username, body.password)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid username or password")
    set_session_cookie(
        response,
        request.app.state.crypto,
        request.app.state.settings,
        user.id,
        is_https=request.url.scheme == "https",
    )
    return {"user": user.to_dict()}


@router.post("/logout")
async def auth_logout(response: Response):
    clear_session_cookie(response)
    return {"ok": True}


@router.post("/plex/pin")
async def plex_start_pin(body: PlexPinStartBody, request: Request):
    try:
        return await request.app.state.plex.start_pin(forward_url=body.forward_url)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Plex OAuth error: {exc}") from exc


@router.get("/plex/pin/{pin_id}")
async def plex_poll_pin(pin_id: int, request: Request, response: Response):
    plex = request.app.state.plex
    token = await plex.check_pin(pin_id)
    if not token:
        return {"authenticated": False}

    account = await plex.resolve_account(token)
    if not account.has_server_access:
        raise HTTPException(status_code=403, detail="Your Plex account does not have access to this Plex server")

    settings = request.app.state.settings
    user = upsert_plex_user(
        request.app.state.db,
        plex_account_id=account.account_id,
        plex_username=account.username,
        plex_thumb=account.thumb,
        is_server_owner=account.is_owner,
        allow_signup=bool(settings.get("security.allow_plex_signup", True)),
        default_auto_approve=bool(settings.get("security.default_auto_approve", False)),
    )
    if not user:
        raise HTTPException(status_code=403, detail="New Plex sign-ups are disabled by the administrator")

    set_session_cookie(
        response,
        request.app.state.crypto,
        settings,
        user.id,
        is_https=request.url.scheme == "https",
    )
    return {"authenticated": True, "user": user.to_dict()}


@router.get("/users")
async def get_users(request: Request, _admin: CurrentUser = Depends(require_admin)):
    return {"users": list_users(request.app.state.db)}


@router.patch("/users/{user_id}")
async def patch_user(
    user_id: int, body: UserPatchBody, request: Request, admin: CurrentUser = Depends(require_admin)
):
    if user_id == admin.id and body.role and body.role != "admin":
        raise HTTPException(status_code=400, detail="Cannot demote yourself")
    updates: list[str] = []
    params: list[object] = []
    if body.role in ("admin", "member"):
        updates.append("role = ?")
        params.append(body.role)
    if body.auto_approve is not None:
        updates.append("auto_approve = ?")
        params.append(1 if body.auto_approve else 0)
    if not updates:
        return {"ok": True}
    params.append(user_id)
    with request.app.state.db.write() as conn:
        conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", params)
    return {"ok": True}


@router.delete("/users/{user_id}")
async def delete_user(user_id: int, request: Request, admin: CurrentUser = Depends(require_admin)):
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="Cannot delete your own account")
    with request.app.state.db.write() as conn:
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    return {"ok": True}
