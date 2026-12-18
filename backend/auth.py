"""Authentication (Plex OAuth PIN + local admin), sliding cookies, and CSRF guard."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request, Response

from backend.config import SettingsStore
from backend.crypto import CryptoBox, hash_password, verify_password
from backend.db import Database, row_to_dict

SESSION_COOKIE = "commissary_session"
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


@dataclass
class CurrentUser:
    id: int
    username: str
    role: str
    auto_approve: bool
    plex_username: str | None = None
    plex_thumb: str | None = None
    has_password: bool = False

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "username": self.username,
            "role": self.role,
            "is_admin": self.is_admin,
            "auto_approve": self.auto_approve,
            "plex_username": self.plex_username,
            "plex_thumb": self.plex_thumb,
            "has_password": self.has_password,
        }


def session_max_age(settings: SettingsStore) -> int:
    try:
        days = int(settings.get("security.session_days", 30))
    except (TypeError, ValueError):
        days = 30
    days = max(0, min(365, days))
    return days * 86400


def set_session_cookie(
    response: Response,
    crypto: CryptoBox,
    settings: SettingsStore,
    user_id: int,
    *,
    is_https: bool = False,
) -> None:
    token = crypto.sign_session({"uid": user_id})
    max_age = session_max_age(settings)
    secure = bool(is_https or settings.get("security.trust_reverse_proxy", False))
    kwargs: dict[str, Any] = {
        "key": SESSION_COOKIE,
        "value": token,
        "httponly": True,
        "samesite": "lax",
        "secure": secure,
        "path": "/",
    }
    if max_age > 0:
        kwargs["max_age"] = max_age
    response.set_cookie(**kwargs)


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE, path="/")


def check_csrf(request: Request) -> None:
    """Reject cross-site state-changing requests authenticated by cookie."""
    if request.method not in _MUTATING_METHODS:
        return
    if SESSION_COOKIE not in request.cookies:
        return
    origin = request.headers.get("origin") or request.headers.get("referer")
    if origin:
        parsed = urlparse(origin)
        origin_host = (parsed.netloc or "").lower()
        req_host = (
            request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
        ).lower()
        if origin_host and req_host and origin_host != req_host:
            raise HTTPException(status_code=403, detail="Cross-site request blocked (CSRF)")


def count_users(db: Database) -> int:
    with db.read() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])


def count_admins(db: Database) -> int:
    with db.read() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM users WHERE role = 'admin'").fetchone()[0])


def get_user_by_id(db: Database, user_id: int) -> CurrentUser | None:
    with db.read() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        return None
    return CurrentUser(
        id=int(row["id"]),
        username=str(row["username"]),
        role=str(row["role"]),
        auto_approve=bool(row["auto_approve"]),
        plex_username=row["plex_username"],
        plex_thumb=row["plex_thumb"],
        has_password=bool(row["password_hash"]),
    )


def set_user_password(db: Database, user_id: int, new_password: str) -> None:
    if len(new_password) < 6:
        raise ValueError("Password must be at least 6 characters.")
    pw_hash = hash_password(new_password)
    with db.write() as conn:
        cur = conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (pw_hash, user_id))
        if cur.rowcount == 0:
            raise LookupError("User not found")


def change_own_password(
    db: Database, user_id: int, current_password: str | None, new_password: str
) -> None:
    if len(new_password) < 6:
        raise ValueError("New password must be at least 6 characters.")
    with db.read() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        raise LookupError("User not found")
    existing_hash = row["password_hash"]
    if existing_hash:
        if not current_password or not verify_password(current_password, existing_hash):
            raise PermissionError("Current password is incorrect.")
    set_user_password(db, user_id, new_password)


def create_local_user(
    db: Database,
    username: str,
    password: str,
    *,
    role: str = "member",
    auto_approve: bool = False,
) -> CurrentUser:
    clean = username.strip()
    if not clean or len(password) < 6:
        raise ValueError("Username required and password must be at least 6 characters.")
    pw_hash = hash_password(password)
    with db.write() as conn:
        cur = conn.execute(
            """INSERT INTO users (username, role, password_hash, auto_approve)
               VALUES (?, ?, ?, ?)""",
            (clean, role, pw_hash, 1 if auto_approve else 0),
        )
        uid = int(cur.lastrowid)
    user = get_user_by_id(db, uid)
    assert user is not None
    return user


def authenticate_local(db: Database, username: str, password: str) -> CurrentUser | None:
    with db.read() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE LOWER(username) = LOWER(?)", (username.strip(),)
        ).fetchone()
    if not row or not verify_password(password, row["password_hash"]):
        return None
    with db.write() as conn:
        conn.execute("UPDATE users SET last_login_at = datetime('now') WHERE id = ?", (row["id"],))
    return get_user_by_id(db, int(row["id"]))


def upsert_plex_user(
    db: Database,
    *,
    plex_account_id: str,
    plex_username: str,
    plex_thumb: str | None,
    is_server_owner: bool,
    allow_signup: bool,
    default_auto_approve: bool,
) -> CurrentUser | None:
    with db.read() as conn:
        existing = conn.execute(
            "SELECT * FROM users WHERE plex_account_id = ?", (str(plex_account_id),)
        ).fetchone()
    if existing:
        with db.write() as conn:
            conn.execute(
                """UPDATE users
                   SET plex_username = ?, plex_thumb = ?, last_login_at = datetime('now')
                   WHERE id = ?""",
                (plex_username, plex_thumb, existing["id"]),
            )
        return get_user_by_id(db, int(existing["id"]))

    if not is_server_owner and not allow_signup:
        return None

    total = count_users(db)
    role = "admin" if (is_server_owner or total == 0) else "member"
    auto_approve = True if role == "admin" else default_auto_approve

    base_name = plex_username.strip() or f"plex_{plex_account_id}"
    candidate = base_name
    suffix = 2
    with db.write() as conn:
        while conn.execute(
            "SELECT 1 FROM users WHERE LOWER(username) = LOWER(?)", (candidate,)
        ).fetchone():
            candidate = f"{base_name}_{suffix}"
            suffix += 1
        cur = conn.execute(
            """INSERT INTO users
               (username, role, plex_account_id, plex_username, plex_thumb, auto_approve, last_login_at)
               VALUES (?, ?, ?, ?, ?, ?, datetime('now'))""",
            (
                candidate,
                role,
                str(plex_account_id),
                plex_username,
                plex_thumb,
                1 if auto_approve else 0,
            ),
        )
        uid = int(cur.lastrowid)
    return get_user_by_id(db, uid)


def list_users(db: Database) -> list[dict[str, Any]]:
    with db.read() as conn:
        rows = conn.execute(
            """SELECT id, username, role, plex_username, plex_thumb, auto_approve,
                      (password_hash IS NOT NULL AND password_hash != '') AS has_password,
                      created_at, last_login_at
               FROM users ORDER BY id ASC"""
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = row_to_dict(r)
        if d is not None:
            d["auto_approve"] = bool(d.get("auto_approve"))
            d["has_password"] = bool(d.get("has_password"))
            out.append(d)
    return out


# ── FastAPI Dependencies ─────────────────────────────────────────────────────


def get_current_user(request: Request) -> CurrentUser | None:
    check_csrf(request)
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    crypto: CryptoBox = request.app.state.crypto
    settings: SettingsStore = request.app.state.settings
    db: Database = request.app.state.db
    max_age = session_max_age(settings) or 86400 * 30
    payload = crypto.verify_session(token, max_age_seconds=max_age)
    if not payload or "uid" not in payload:
        return None
    user = get_user_by_id(db, int(payload["uid"]))
    if user:
        request.state.refresh_session_uid = user.id
    return user


def require_user(user: CurrentUser | None = Depends(get_current_user)) -> CurrentUser:
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return user


def require_admin(user: CurrentUser = Depends(require_user)) -> CurrentUser:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin permissions required")
    return user
