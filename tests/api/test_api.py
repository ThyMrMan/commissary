"""FastAPI endpoint tests: setup/auth/CSRF, requests workflow, overrides, libraries, and migration."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.auth import create_local_user
from backend.config import RuntimePaths
from backend.main import create_app


@pytest.fixture()
def client(tmp_path: Path):
    paths = RuntimePaths(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        db_path=tmp_path / "data" / "commissary.db",
        key_path=tmp_path / "config" / ".encryption_key",
        host="127.0.0.1",
        port=8080,
        url_base="",
    )
    app = create_app(paths=paths, start_scheduler=False)
    with TestClient(app) as c:
        yield c


def test_health_setup_auth_and_csrf(client: TestClient):
    assert client.get("/api/health").json()["status"] == "ok"
    sw = client.get("/sw.js")
    assert sw.status_code == 200 and "javascript" in sw.headers["content-type"]
    assert "unregister" in sw.text
    me = client.get("/api/auth/me").json()
    assert me["needs_setup"] is True and me["user"] is None

    # Create initial admin
    r = client.post("/api/auth/setup", json={"username": "admin", "password": "password123"})
    assert r.status_code == 200
    assert r.json()["user"]["is_admin"] is True

    # CSRF check blocks mismatched cross-site Origin on cookie-auth POST
    bad = client.post(
        "/api/settings",
        json={},
        headers={"Origin": "https://evil.example"},
    )
    assert bad.status_code in (403, 405)

    bad_put = client.put(
        "/api/settings",
        json={"prowlarr.url": "http://evil"},
        headers={"Origin": "https://evil.example"},
    )
    assert bad_put.status_code == 403


def test_member_request_and_admin_approval_flow(client: TestClient):
    client.post("/api/auth/setup", json={"username": "admin", "password": "password123"})
    create_local_user(client.app.state.db, "bob", "bobpass123", role="member", auto_approve=False)

    # Sign in as member
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"username": "bob", "password": "bobpass123"}).status_code == 200

    # Member cannot access admin settings
    assert client.get("/api/settings").status_code == 403

    # Member submits movie request -> pending
    req = client.post(
        "/api/requests",
        json={"kind": "movie", "tmdb_id": 693134, "title": "Dune: Part Two", "year": 2024},
    )
    assert req.status_code == 200
    assert req.json()["status"] == "pending"
    req_id = req.json()["id"]

    # Member cannot approve own request
    assert client.post(f"/api/requests/{req_id}/approve", json={}).status_code == 403

    # Admin logs in and approves -> adds to wishlist
    client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"username": "admin", "password": "password123"})
    app_r = client.post(f"/api/requests/{req_id}/approve", json={"admin_note": "On it!"})
    assert app_r.status_code == 200
    assert app_r.json()["wishlist_added"] == 1

    wl = client.get("/api/wishlist").json()["items"]
    assert len(wl) == 1 and wl[0]["tmdb_id"] == 693134


def test_overrides_libraries_and_migration_upload(client: TestClient, tmp_path: Path):
    client.post("/api/auth/setup", json={"username": "admin", "password": "password123"})

    # Default seeded libraries & profiles exist
    assert len(client.get("/api/libraries").json()["libraries"]) == 3
    assert len(client.get("/api/quality-profiles").json()["profiles"]) == 4

    # Save pre-owned override with Commissary 'only' pack_preference + TVDB numbering
    ovr = client.put(
        "/api/library/overrides/show/37854",
        json={
            "pack_preference": "only",
            "series_type": "anime",
            "numbering_source": "tvdb",
            "release_group_allow": ["SubsPlease"],
            "manual_aliases": ["OP"],
            "import_locked": True,
        },
    )
    assert ovr.status_code == 200

    # Upload a mini legacy SoulSync video_library.db via multipart endpoint
    legacy = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(legacy))
    conn.execute(
        "CREATE TABLE video_wishlist (id INTEGER PRIMARY KEY, kind TEXT, tmdb_id INTEGER, title TEXT, year INTEGER, poster_url TEXT, season_number INTEGER, episode_number INTEGER, air_date TEXT, status TEXT)"
    )
    conn.execute(
        "INSERT INTO video_wishlist VALUES (1, 'movie', 155, 'The Dark Knight', 2008, NULL, NULL, NULL, NULL, 'wanted')"
    )
    conn.commit()
    conn.close()

    with legacy.open("rb") as fh:
        up = client.post(
            "/api/settings/migrate-soulsync/upload",
            files={"file": ("video_library.db", fh, "application/octet-stream")},
        )
    assert up.status_code == 200
    assert up.json()["imported"]["wishlist"] == 1


def test_move_show_between_tv_and_anime_libraries(client: TestClient, tmp_path: Path):
    client.post("/api/auth/setup", json={"username": "admin", "password": "password123"})
    db = client.app.state.db
    tv_root = tmp_path / "media" / "tv"
    anime_root = tmp_path / "media" / "anime"
    ep_src = tv_root / "Bleach (2004)" / "Season 01" / "Bleach - S01E01.mkv"
    ep_src.parent.mkdir(parents=True)
    ep_src.write_bytes(b"anime episode bytes" * 50)

    with db.write() as conn:
        tv_id = conn.execute("SELECT id FROM libraries WHERE series_type='standard' AND kind='show'").fetchone()["id"]
        anime_id = conn.execute("SELECT id FROM libraries WHERE series_type='anime' AND kind='show'").fetchone()["id"]
        conn.execute("UPDATE libraries SET root_path=? WHERE id=?", (str(tv_root), tv_id))
        conn.execute("UPDATE libraries SET root_path=? WHERE id=?", (str(anime_root), anime_id))
        cur = conn.execute(
            "INSERT INTO shows (tmdb_id, tvdb_id, library_id, title, year, series_type) VALUES (30984, 74796, ?, 'Bleach', 2004, 'standard')",
            (tv_id,),
        )
        show_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO episodes (show_id, season_number, episode_number, absolute_number, title, has_file, file_path, quality_label) VALUES (?, 1, 1, 1, 'The Day I Became a Shinigami', 1, ?, 'WEBDL-1080p')",
            (show_id, str(ep_src)),
        )

    res = client.post(
        f"/api/library/shows/{show_id}/move",
        json={"target_library_id": anime_id, "move_files": True},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["moved_files"] == 1 and body["target_library"] == "Anime"
    assert not ep_src.exists()
    moved_files = list(anime_root.rglob("*.mkv"))
    assert len(moved_files) == 1 and "S01E01 - 001" in moved_files[0].name

    detail = client.get(f"/api/library/shows/{show_id}").json()
    assert detail["show"]["library_id"] == anime_id
    assert detail["show"]["series_type"] == "anime"


def test_user_management_and_password_changes(client: TestClient):
    setup = client.post("/api/auth/setup", json={"username": "admin", "password": "password123"})
    assert setup.status_code == 200
    admin_id = setup.json()["user"]["id"]
    assert setup.json()["user"]["has_password"] is True

    # Admin changes own password: wrong current password rejected
    bad_pw = client.post(
        "/api/auth/password",
        json={"current_password": "wrongpassword", "new_password": "newpassword123"},
    )
    assert bad_pw.status_code == 403

    ok_pw = client.post(
        "/api/auth/password",
        json={"current_password": "password123", "new_password": "newpassword123"},
    )
    assert ok_pw.status_code == 200

    # Verify old password fails and new password succeeds
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"username": "admin", "password": "password123"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin", "password": "newpassword123"}).status_code == 200

    # Admin creates a new local user
    created = client.post(
        "/api/auth/users",
        json={"username": "alice", "password": "alicepass1", "role": "member", "auto_approve": True},
    )
    assert created.status_code == 200
    alice_id = created.json()["user"]["id"]

    # Duplicate username blocked
    dup = client.post(
        "/api/auth/users",
        json={"username": "alice", "password": "alicepass2", "role": "member"},
    )
    assert dup.status_code == 400

    # Admin resets alice's password & promotes role
    upd = client.patch(
        f"/api/auth/users/{alice_id}",
        json={"role": "admin", "password": "aliceNewPass9"},
    )
    assert upd.status_code == 200 and upd.json()["user"]["role"] == "admin"

    # Cannot delete self
    assert client.delete(f"/api/auth/users/{admin_id}").status_code == 400

    # Alice can log in with the reset password
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"username": "alice", "password": "aliceNewPass9"}).status_code == 200

    # Switch back to admin and delete alice
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"username": "admin", "password": "newpassword123"}).status_code == 200
    assert client.delete(f"/api/auth/users/{alice_id}").status_code == 200

    users = client.get("/api/auth/users").json()["users"]
    assert [u["username"] for u in users] == ["admin"]


