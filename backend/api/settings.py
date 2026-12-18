"""Admin settings, libraries, quality profiles, service tests, jobs, and SoulSync DB migration."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel

from backend.auth import CurrentUser, require_admin, require_user
from backend.domain.quality import QUALITY_LADDER
from backend.migrate_soulsync import import_from_soulsync_db

router = APIRouter(tags=["settings"])


class LibraryBody(BaseModel):
    name: str
    kind: str  # movie | show
    series_type: str = "standard"  # standard | anime
    root_path: str = ""
    plex_section_key: str = ""
    qbit_category: str = ""
    path_mapping_from: str = ""
    path_mapping_to: str = ""
    quality_profile_id: int | None = None
    folder_template: str = ""
    naming_template: str = ""
    season_folder_template: str = "Season {Season:00}"
    colon_replacement: str = "smart"
    auto_search: bool = True
    allow_upgrades: bool = True
    is_default: bool = False


class QualityProfileBody(BaseModel):
    name: str
    kind: str  # movie | show
    allowed_qualities: list[str] = []
    cutoff_quality: str = "WEBDL-1080p"
    upgrade_allowed: bool = True
    custom_formats: list[dict[str, Any]] = []
    season_pack_preference: str = "prefer_packs"
    min_pack_episodes: int = 2
    preferred_languages: list[str] = ["en"]
    reject_terms: list[str] = []
    require_terms: list[str] = []
    min_size_mb: int = 0
    max_size_mb: int = 0
    is_default: bool = False


class MigratePathBody(BaseModel):
    source_db_path: str
    replace_defaults: bool = False


@router.get("/api/settings")
async def get_settings(request: Request, _admin: CurrentUser = Depends(require_admin)):
    return {
        "settings": request.app.state.settings.get_all(mask_secrets=True),
        "quality_ladder": QUALITY_LADDER,
    }


@router.put("/api/settings")
async def update_settings(
    values: dict[str, Any], request: Request, _admin: CurrentUser = Depends(require_admin)
):
    request.app.state.settings.update_many(values)
    request.app.state.scheduler.wake()
    return {"ok": True, "settings": request.app.state.settings.get_all(mask_secrets=True)}


@router.post("/api/settings/test/{service}")
async def test_service(
    service: str, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    if service == "tmdb":
        ok, msg = await request.app.state.tmdb.test_connection()
        return {"ok": ok, "message": msg}
    if service == "tvdb":
        ok, msg = await request.app.state.tvdb.test_connection()
        return {"ok": ok, "message": msg}
    if service == "prowlarr":
        ok, msg = await request.app.state.prowlarr.test_connection()
        return {"ok": ok, "message": msg}
    if service == "qbittorrent":
        ok, msg = await request.app.state.qbit.test_connection()
        return {"ok": ok, "message": msg}
    if service == "plex":
        ok, msg, mid = await request.app.state.plex.test_connection()
        return {"ok": ok, "message": msg, "machine_id": mid}
    raise HTTPException(status_code=400, detail=f"Unknown service: {service}")


@router.get("/api/settings/plex/sections")
async def list_plex_sections(request: Request, _admin: CurrentUser = Depends(require_admin)):
    if not request.app.state.plex.configured:
        return {"sections": []}
    return {"sections": await request.app.state.plex.list_sections()}


# ── Libraries CRUD ──────────────────────────────────────────────────────────


@router.get("/api/libraries")
async def get_libraries(request: Request, _user: CurrentUser = Depends(require_user)):
    with request.app.state.db.read() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                """SELECT l.*, qp.name AS quality_profile_name
                   FROM libraries l
                   LEFT JOIN quality_profiles qp ON qp.id = l.quality_profile_id
                   ORDER BY l.kind ASC, l.is_default DESC, l.name ASC"""
            ).fetchall()
        ]
    return {"libraries": rows}


@router.post("/api/libraries")
async def create_library(
    body: LibraryBody, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    if request.app.state.plex.configured and not body.plex_section_key.strip():
        raise HTTPException(status_code=400, detail="Plex section is required to link and sync this library")
    with request.app.state.db.write() as conn:
        if body.is_default:
            conn.execute("UPDATE libraries SET is_default = 0 WHERE kind = ?", (body.kind,))
        cur = conn.execute(
            """INSERT INTO libraries
               (name, kind, series_type, root_path, plex_section_key, qbit_category,
                path_mapping_from, path_mapping_to, quality_profile_id,
                folder_template, naming_template, season_folder_template,
                colon_replacement, auto_search, allow_upgrades, is_default)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                body.name.strip(),
                body.kind,
                body.series_type,
                body.root_path.strip(),
                body.plex_section_key.strip(),
                body.qbit_category.strip(),
                body.path_mapping_from.strip(),
                body.path_mapping_to.strip(),
                body.quality_profile_id,
                body.folder_template.strip(),
                body.naming_template.strip(),
                body.season_folder_template.strip(),
                body.colon_replacement,
                1 if body.auto_search else 0,
                1 if body.allow_upgrades else 0,
                1 if body.is_default else 0,
            ),
        )
        return {"id": int(cur.lastrowid)}


@router.put("/api/libraries/{lib_id}")
async def update_library(
    lib_id: int, body: LibraryBody, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    if request.app.state.plex.configured and not body.plex_section_key.strip():
        raise HTTPException(status_code=400, detail="Plex section is required to link and sync this library")
    with request.app.state.db.write() as conn:
        if body.is_default:
            conn.execute("UPDATE libraries SET is_default = 0 WHERE kind = ?", (body.kind,))
        conn.execute(
            """UPDATE libraries SET
               name=?, kind=?, series_type=?, root_path=?, plex_section_key=?, qbit_category=?,
               path_mapping_from=?, path_mapping_to=?, quality_profile_id=?,
               folder_template=?, naming_template=?, season_folder_template=?,
               colon_replacement=?, auto_search=?, allow_upgrades=?, is_default=?
               WHERE id=?""",
            (
                body.name.strip(),
                body.kind,
                body.series_type,
                body.root_path.strip(),
                body.plex_section_key.strip(),
                body.qbit_category.strip(),
                body.path_mapping_from.strip(),
                body.path_mapping_to.strip(),
                body.quality_profile_id,
                body.folder_template.strip(),
                body.naming_template.strip(),
                body.season_folder_template.strip(),
                body.colon_replacement,
                1 if body.auto_search else 0,
                1 if body.allow_upgrades else 0,
                1 if body.is_default else 0,
                lib_id,
            ),
        )
    return {"ok": True}


@router.delete("/api/libraries/{lib_id}")
async def delete_library(
    lib_id: int, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    with request.app.state.db.write() as conn:
        conn.execute("DELETE FROM libraries WHERE id = ?", (lib_id,))
    return {"ok": True}


# ── Quality Profiles CRUD ───────────────────────────────────────────────────


def _serialize_profile(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    for col, key in (
        ("allowed_qualities_json", "allowed_qualities"),
        ("custom_formats_json", "custom_formats"),
        ("preferred_languages_json", "preferred_languages"),
        ("reject_terms_json", "reject_terms"),
        ("require_terms_json", "require_terms"),
    ):
        try:
            out[key] = json.loads(out.pop(col, "[]") or "[]")
        except ValueError:
            out[key] = []
    return out


@router.get("/api/quality-profiles")
async def list_quality_profiles(request: Request, _user: CurrentUser = Depends(require_user)):
    with request.app.state.db.read() as conn:
        rows = [
            _serialize_profile(dict(r))
            for r in conn.execute("SELECT * FROM quality_profiles ORDER BY kind, is_default DESC, name").fetchall()
        ]
    return {"profiles": rows}


@router.post("/api/quality-profiles")
async def create_quality_profile(
    body: QualityProfileBody, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    with request.app.state.db.write() as conn:
        cur = conn.execute(
            """INSERT INTO quality_profiles
               (name, kind, allowed_qualities_json, cutoff_quality, upgrade_allowed,
                custom_formats_json, season_pack_preference, min_pack_episodes,
                preferred_languages_json, reject_terms_json, require_terms_json,
                min_size_mb, max_size_mb, is_default)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                body.name.strip(),
                body.kind,
                json.dumps(body.allowed_qualities),
                body.cutoff_quality,
                1 if body.upgrade_allowed else 0,
                json.dumps(body.custom_formats),
                body.season_pack_preference,
                body.min_pack_episodes,
                json.dumps(body.preferred_languages),
                json.dumps(body.reject_terms),
                json.dumps(body.require_terms),
                body.min_size_mb,
                body.max_size_mb,
                1 if body.is_default else 0,
            ),
        )
        return {"id": int(cur.lastrowid)}


@router.put("/api/quality-profiles/{prof_id}")
async def update_quality_profile(
    prof_id: int, body: QualityProfileBody, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    with request.app.state.db.write() as conn:
        conn.execute(
            """UPDATE quality_profiles SET
               name=?, kind=?, allowed_qualities_json=?, cutoff_quality=?, upgrade_allowed=?,
               custom_formats_json=?, season_pack_preference=?, min_pack_episodes=?,
               preferred_languages_json=?, reject_terms_json=?, require_terms_json=?,
               min_size_mb=?, max_size_mb=?, is_default=?
               WHERE id=?""",
            (
                body.name.strip(),
                body.kind,
                json.dumps(body.allowed_qualities),
                body.cutoff_quality,
                1 if body.upgrade_allowed else 0,
                json.dumps(body.custom_formats),
                body.season_pack_preference,
                body.min_pack_episodes,
                json.dumps(body.preferred_languages),
                json.dumps(body.reject_terms),
                json.dumps(body.require_terms),
                body.min_size_mb,
                body.max_size_mb,
                1 if body.is_default else 0,
                prof_id,
            ),
        )
    return {"ok": True}


@router.delete("/api/quality-profiles/{prof_id}")
async def delete_quality_profile(
    prof_id: int, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    with request.app.state.db.write() as conn:
        conn.execute("DELETE FROM quality_profiles WHERE id = ?", (prof_id,))
    return {"ok": True}


# ── Jobs & SoulSync One-Shot Migration ──────────────────────────────────────


@router.get("/api/jobs/runs")
async def list_job_runs(request: Request, _admin: CurrentUser = Depends(require_admin)):
    with request.app.state.db.read() as conn:
        rows = [
            dict(r)
            for r in conn.execute("SELECT * FROM job_runs ORDER BY id DESC LIMIT 40").fetchall()
        ]
    return {"runs": rows}


@router.post("/api/jobs/{name}/run")
async def trigger_job(name: str, request: Request, _admin: CurrentUser = Depends(require_admin)):
    if name not in ("plex_sync", "rss_sync", "wishlist_drain", "show_monitor", "download_poll"):
        raise HTTPException(status_code=400, detail=f"Unknown job: {name}")
    return await request.app.state.scheduler.trigger_job(name)


@router.post("/api/settings/migrate-soulsync")
async def migrate_soulsync_by_path(
    body: MigratePathBody, request: Request, _admin: CurrentUser = Depends(require_admin)
):
    try:
        return import_from_soulsync_db(
            request.app.state.db,
            request.app.state.settings,
            Path(body.source_db_path),
            replace_default_libraries=body.replace_defaults,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Migration failed: {exc}") from exc


@router.post("/api/settings/migrate-soulsync/upload")
async def migrate_soulsync_upload(
    request: Request,
    file: UploadFile = File(...),
    replace_defaults: bool = False,
    _admin: CurrentUser = Depends(require_admin),
):
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        tmp.write(await file.read())
        tmp_path = Path(tmp.name)
    try:
        return import_from_soulsync_db(
            request.app.state.db,
            request.app.state.settings,
            tmp_path,
            replace_default_libraries=replace_defaults,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Migration failed: {exc}") from exc
    finally:
        tmp_path.unlink(missing_ok=True)
