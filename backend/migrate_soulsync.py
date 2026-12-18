"""One-shot importer from a legacy SoulSync / Commissary video_library.db.

Usage (CLI):
    python -m backend.migrate_soulsync /path/to/video_library.db

Also callable from the Settings admin API (``import_from_soulsync_db``).
Imports:
  * Video libraries (name, kind, root_path, qbit category, naming templates, series_type)
  * Quality profiles (allowed qualities, cutoff, upgrade flag, pack preference)
  * Per-title overrides (both owned movies/shows overrides AND Commissary video_title_overrides)
  * Active movie & episode wishlist rows (skipping YouTube 'video' rows)
  * Selected non-secret settings (URLs, seeding goals, import mode)
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any

from backend.config import RuntimePaths, SettingsStore
from backend.crypto import CryptoBox
from backend.db import Database


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {
        str(r[0])
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _parse_json(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        return default


def import_from_soulsync_db(
    target_db: Database,
    target_settings: SettingsStore,
    source_db_path: Path,
    *,
    replace_default_libraries: bool = False,
) -> dict[str, Any]:
    """Import libraries, quality profiles, title overrides, wishlist, and settings from video_library.db."""
    src_path = Path(source_db_path)
    if not src_path.is_file():
        raise FileNotFoundError(f"Source database not found: {src_path}")

    src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    counts = {
        "quality_profiles": 0,
        "libraries": 0,
        "title_overrides": 0,
        "wishlist": 0,
        "settings": 0,
    }
    try:
        tables = _tables(src)

        # 1. Quality profiles (if present in legacy DB)
        prof_id_map: dict[int, int] = {}
        for tbl in ("video_quality_profiles", "quality_profiles"):
            if tbl in tables:
                cols = _columns(src, tbl)
                for row in src.execute(f"SELECT * FROM {tbl}").fetchall():
                    d = dict(row)
                    name = str(d.get("name") or "").strip()
                    if not name:
                        continue
                    kind = "movie" if str(d.get("kind") or "movie") == "movie" else "show"
                    allowed = _parse_json(d.get("allowed_qualities") or d.get("qualities") or d.get("allowed_qualities_json"), [])
                    cutoff = str(d.get("cutoff_quality") or d.get("cutoff") or "WEBDL-1080p")
                    upgrade = 1 if d.get("upgrade_allowed", d.get("upgrades_allowed", 1)) else 0
                    pack_pref = str(d.get("season_pack_preference") or "prefer_packs")
                    min_pack = int(d.get("season_pack_min_missing") or d.get("min_pack_episodes") or 2)
                    with target_db.write() as conn:
                        existing = conn.execute(
                            "SELECT id FROM quality_profiles WHERE name = ?", (name,)
                        ).fetchone()
                        if existing:
                            new_id = int(existing["id"])
                        else:
                            cur = conn.execute(
                                """INSERT INTO quality_profiles
                                   (name, kind, allowed_qualities_json, cutoff_quality, upgrade_allowed,
                                    season_pack_preference, min_pack_episodes)
                                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                                (name, kind, json.dumps(allowed), cutoff, upgrade, pack_pref, min_pack),
                            )
                            new_id = int(cur.lastrowid)
                            counts["quality_profiles"] += 1
                    if "id" in cols and d.get("id") is not None:
                        prof_id_map[int(d["id"])] = new_id
                break

        # 2. Video libraries
        lib_id_map: dict[int, int] = {}
        if "video_libraries" in tables:
            src_libs = [dict(r) for r in src.execute("SELECT * FROM video_libraries WHERE enabled = 1").fetchall()]
            if src_libs and replace_default_libraries:
                with target_db.write() as conn:
                    conn.execute("DELETE FROM libraries")
            for row in src_libs:
                name = str(row.get("name") or "").strip()
                if not name:
                    continue
                kind = "movie" if str(row.get("kind")) == "movie" else "show"
                opts = _parse_json(row.get("options"), {})
                series_type = "anime" if str(opts.get("series_type") or "").lower() == "anime" or "anime" in name.lower() else "standard"
                root_path = str(row.get("path") or "").strip()
                qbit_cat = str(opts.get("torrent_category") or opts.get("qbit_category") or "")
                folder_tpl = str(opts.get("folder_template") or opts.get("movie_folder_template") or opts.get("show_folder_template") or "")
                file_tpl = str(opts.get("naming_template") or opts.get("movie_template") or opts.get("episode_template") or "")
                season_tpl = str(opts.get("season_folder_template") or "Season {Season:00}")
                old_pid = opts.get("quality_profile_id")
                mapped_pid = prof_id_map.get(int(old_pid)) if old_pid not in (None, "") else None
                with target_db.write() as conn:
                    existing = conn.execute("SELECT id FROM libraries WHERE name = ?", (name,)).fetchone()
                    if existing:
                        conn.execute(
                            """UPDATE libraries SET root_path = CASE WHEN ? != '' THEN ? ELSE root_path END,
                               qbit_category = CASE WHEN ? != '' THEN ? ELSE qbit_category END,
                               series_type = ?,
                               folder_template = CASE WHEN ? != '' THEN ? ELSE folder_template END,
                               naming_template = CASE WHEN ? != '' THEN ? ELSE naming_template END
                               WHERE id = ?""",
                            (
                                root_path, root_path, qbit_cat, qbit_cat, series_type,
                                folder_tpl, folder_tpl, file_tpl, file_tpl, existing["id"],
                            ),
                        )
                        new_lib_id = int(existing["id"])
                    else:
                        cur = conn.execute(
                            """INSERT INTO libraries
                               (name, kind, series_type, root_path, qbit_category, quality_profile_id,
                                folder_template, naming_template, season_folder_template,
                                auto_search, allow_upgrades, is_default)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                name,
                                kind,
                                series_type,
                                root_path,
                                qbit_cat,
                                mapped_pid,
                                folder_tpl,
                                file_tpl,
                                season_tpl,
                                1 if opts.get("auto_search", True) else 0,
                                1 if opts.get("allow_upgrades", True) else 0,
                                int(row.get("is_default") or 0),
                            ),
                        )
                        new_lib_id = int(cur.lastrowid)
                        counts["libraries"] += 1
                if row.get("id") is not None:
                    lib_id_map[int(row["id"])] = new_lib_id

        # 3. Title overrides (Commissary video_title_overrides + owned shows/movies columns)
        if "video_title_overrides" in tables:
            for row in src.execute("SELECT * FROM video_title_overrides").fetchall():
                d = dict(row)
                kind = "movie" if str(d.get("kind")) == "movie" else "show"
                if not d.get("tmdb_id"):
                    continue
                aliases = _parse_json(d.get("aka_titles"), [])
                pack_pref = str(d.get("season_pack_mode") or "auto")
                series_type = d.get("series_type")
                with target_db.write() as conn:
                    conn.execute(
                        """INSERT INTO title_overrides
                           (kind, tmdb_id, pack_preference, series_type, manual_aliases_json)
                           VALUES (?, ?, ?, ?, ?)
                           ON CONFLICT(kind, tmdb_id) DO UPDATE SET
                               pack_preference = excluded.pack_preference,
                               series_type = COALESCE(excluded.series_type, title_overrides.series_type),
                               manual_aliases_json = excluded.manual_aliases_json,
                               updated_at = datetime('now')""",
                        (kind, int(d["tmdb_id"]), pack_pref, series_type, json.dumps(aliases)),
                    )
                counts["title_overrides"] += 1

        for entity_kind, tbl in (("movie", "movies"), ("show", "shows")):
            if tbl not in tables:
                continue
            cols = _columns(src, tbl)
            if "tmdb_id" not in cols:
                continue
            for row in src.execute(f"SELECT * FROM {tbl} WHERE tmdb_id IS NOT NULL").fetchall():
                d = dict(row)
                rg_allow = _parse_json(d.get("release_group_allow"), [])
                rg_block = _parse_json(d.get("release_group_block"), [])
                aliases = _parse_json(d.get("manual_aliases"), [])
                pack_pref = str(d.get("pack_preference") or "auto")
                locked = int(d.get("import_locked") or 0)
                num_src = d.get("numbering_source") if "numbering_source" in cols else None
                if not (rg_allow or rg_block or aliases or pack_pref != "auto" or locked or num_src):
                    continue
                with target_db.write() as conn:
                    conn.execute(
                        """INSERT INTO title_overrides
                           (kind, tmdb_id, pack_preference, numbering_source,
                            release_group_allow_json, release_group_block_json,
                            manual_aliases_json, import_locked)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                           ON CONFLICT(kind, tmdb_id) DO UPDATE SET
                               pack_preference = CASE WHEN excluded.pack_preference != 'auto' THEN excluded.pack_preference ELSE title_overrides.pack_preference END,
                               numbering_source = COALESCE(excluded.numbering_source, title_overrides.numbering_source),
                               release_group_allow_json = excluded.release_group_allow_json,
                               release_group_block_json = excluded.release_group_block_json,
                               manual_aliases_json = excluded.manual_aliases_json,
                               import_locked = MAX(title_overrides.import_locked, excluded.import_locked),
                               updated_at = datetime('now')""",
                        (
                            entity_kind,
                            int(d["tmdb_id"]),
                            pack_pref,
                            num_src if num_src in ("tmdb", "tvdb") else None,
                            json.dumps(rg_allow),
                            json.dumps(rg_block),
                            json.dumps(aliases),
                            locked,
                        ),
                    )
                counts["title_overrides"] += 1

        # 4. Active Wishlist (movies & episodes only — skips YouTube 'video' rows)
        if "video_wishlist" in tables:
            w_cols = _columns(src, "video_wishlist")
            rows = src.execute(
                "SELECT * FROM video_wishlist WHERE kind IN ('movie', 'episode') AND status NOT IN ('downloaded', 'completed')"
            ).fetchall()
            for row in rows:
                d = dict(row)
                tid = d.get("tmdb_id")
                if not tid:
                    continue
                kind = str(d["kind"])
                s_num = d.get("season_number")
                e_num = d.get("episode_number")
                old_lib = d.get("video_library_id") if "video_library_id" in w_cols else None
                mapped_lib = lib_id_map.get(int(old_lib)) if old_lib not in (None, "") else None
                with target_db.write() as conn:
                    exists = conn.execute(
                        """SELECT 1 FROM wishlist
                           WHERE kind=? AND tmdb_id=?
                           AND COALESCE(season_number, -1) = COALESCE(?, -1)
                           AND COALESCE(episode_number, -1) = COALESCE(?, -1)""",
                        (kind, int(tid), s_num, e_num),
                    ).fetchone()
                    if exists:
                        continue
                    conn.execute(
                        """INSERT INTO wishlist
                           (kind, tmdb_id, target_library_id, title, year, poster_url,
                            season_number, episode_number, air_date, status)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'wanted')""",
                        (
                            kind,
                            int(tid),
                            mapped_lib,
                            str(d.get("title") or ""),
                            d.get("year"),
                            d.get("poster_url"),
                            s_num,
                            e_num,
                            d.get("air_date"),
                        ),
                    )
                counts["wishlist"] += 1

        # 5. Selected non-secret settings from video_settings
        if "video_settings" in tables:
            setting_map = {
                "plex_url": "plex.url",
                "prowlarr_url": "prowlarr.url",
                "qbittorrent_url": "qbittorrent.url",
            }
            for row in src.execute("SELECT key, value FROM video_settings").fetchall():
                dest_key = setting_map.get(str(row["key"]))
                val = str(row["value"] or "").strip()
                if dest_key and val and not target_settings.get(dest_key):
                    target_settings.set(dest_key, val)
                    counts["settings"] += 1
    finally:
        src.close()

    return {"ok": True, "imported": counts}


def main() -> None:
    parser = argparse.ArgumentParser(description="Import SoulSync video_library.db into Commissary v2")
    parser.add_argument("source_db", help="Path to SoulSync/Commissary video_library.db")
    parser.add_argument(
        "--replace-defaults",
        action="store_true",
        help="Replace Commissary v2's default libraries when source libraries exist",
    )
    args = parser.parse_args()
    paths = RuntimePaths.from_env()
    db = Database(paths.db_path)
    crypto = CryptoBox(paths.key_path)
    settings = SettingsStore(db, crypto)
    result = import_from_soulsync_db(
        db, settings, Path(args.source_db), replace_default_libraries=args.replace_defaults
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
