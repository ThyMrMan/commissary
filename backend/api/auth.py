"""Authentication, Plex OAuth PIN sign-in, and user management routes."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from backend.auth import (
    CurrentUser,
    authenticate_local,
    change_own_password,
    clear_session_cookie,
    count_admins,
    count_users,
    create_local_user,
    get_current_user,
    get_user_by_id,
    list_users,
    require_admin,
    require_user,
    set_session_cookie,
    set_user_password,
    upsert_plex_user,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LocalAuthBody(BaseModel):
    username: str
    password: str


class PlexPinStartBody(BaseModel):
    forward_url: str = ""


class UserCreateBody(BaseModel):
    username: str
    password: str
    role: str = "member"
    auto_approve: bool = False


class UserPatchBody(BaseModel):
    username: str | None = None
    password: str | None = None
    role: str | None = None
    auto_approve: bool | None = None


class PasswordChangeBody(BaseModel):
    current_password: str | None = None
    new_password: str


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


@router.post("/password")
async def auth_change_password(
    body: PasswordChangeBody,
    request: Request,
    user: CurrentUser = Depends(require_user),
):
    try:
        change_own_password(
            request.app.state.db, user.id, body.current_password, body.new_password
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True}


@router.get("/users")
async def get_users(request: Request, _admin: CurrentUser = Depends(require_admin)):
    return {"users": list_users(request.app.state.db)}


@router.post("/users")
async def post_user(
    body: UserCreateBody, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    role = body.role if body.role in ("admin", "member") else "member"
    try:
        user = create_local_user(
            request.app.state.db,
            body.username,
            body.password,
            role=role,
            auto_approve=body.auto_approve,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=400, detail="Username already exists") from exc
    return {"user": user.to_dict()}


@router.patch("/users/{user_id}")
async def patch_user(
    user_id: int, body: UserPatchBody, request: Request, admin: CurrentUser = Depends(require_admin)
):
    db = request.app.state.db
    target = get_user_by_id(db, user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    if user_id == admin.id and body.role and body.role != "admin":
        raise HTTPException(status_code=400, detail="Cannot demote yourself")
    if target.is_admin and body.role == "member" and count_admins(db) <= 1:
        raise HTTPException(status_code=400, detail="Cannot demote the last admin user")

    updates: list[str] = []
    params: list[object] = []
    if body.username is not None:
        clean = body.username.strip()
        if not clean:
            raise HTTPException(status_code=400, detail="Username cannot be empty")
        updates.append("username = ?")
        params.append(clean)
    if body.role in ("admin", "member"):
        updates.append("role = ?")
        params.append(body.role)
    if body.auto_approve is not None:
        updates.append("auto_approve = ?")
        params.append(1 if body.auto_approve else 0)
    if updates:
        params.append(user_id)
        try:
            with db.write() as conn:
                conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", params)
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=400, detail="Username already exists") from exc

    if body.password is not None:
        if user_id == admin.id:
            raise HTTPException(
                status_code=400,
                detail="Use Change My Password (/api/auth/password) to update your own password",
            )
        try:
            set_user_password(db, user_id, body.password)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    updated = get_user_by_id(db, user_id)
    return {"ok": True, "user": updated.to_dict() if updated else None}


@router.delete("/users/{user_id}")
async def delete_user(user_id: int, request: Request, admin: CurrentUser = Depends(require_admin)):
    db = request.app.state.db
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="Cannot delete your own account")
    target = get_user_by_id(db, user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    if target.is_admin and count_admins(db) <= 1:
        raise HTTPException(status_code=400, detail="Cannot delete the last admin user")
    with db.write() as conn:
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    return {"ok": True}
