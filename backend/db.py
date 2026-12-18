"""Single unified SQLite WAL database with serialized writes and default seeds."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_SCHEMA_PATH = Path(__file__).with_name("schema.sql")

DEFAULT_MOVIE_QUALITIES = [
    "Remux-2160p",
    "Bluray-2160p",
    "WEBDL-2160p",
    "WEBRip-2160p",
    "Remux-1080p",
    "Bluray-1080p",
    "WEBDL-1080p",
    "WEBRip-1080p",
    "Bluray-720p",
    "WEBDL-720p",
]

DEFAULT_SHOW_QUALITIES = [
    "Bluray-1080p",
    "WEBDL-1080p",
    "WEBRip-1080p",
    "HDTV-1080p",
    "Bluray-720p",
    "WEBDL-720p",
    "WEBRip-720p",
    "HDTV-720p",
]


class Database:
    """Thin SQLite wrapper: WAL mode, serialized write lock, zero idle threads."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock:
            conn = self._connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        schema_sql = _SCHEMA_PATH.read_text(encoding="utf-8")
        with self.write() as conn:
            conn.executescript(schema_sql)
            self._seed_defaults(conn)

    def _seed_defaults(self, conn: sqlite3.Connection) -> None:
        has_profiles = conn.execute("SELECT 1 FROM quality_profiles LIMIT 1").fetchone()
        if not has_profiles:
            conn.execute(
                """INSERT INTO quality_profiles
                   (name, kind, allowed_qualities_json, cutoff_quality, upgrade_allowed,
                    season_pack_preference, min_pack_episodes, is_default)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    "HD-1080p",
                    "movie",
                    json.dumps(DEFAULT_MOVIE_QUALITIES[4:]),
                    "WEBDL-1080p",
                    1,
                    "prefer_packs",
                    2,
                    1,
                ),
            )
            movie_1080_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

            conn.execute(
                """INSERT INTO quality_profiles
                   (name, kind, allowed_qualities_json, cutoff_quality, upgrade_allowed,
                    season_pack_preference, min_pack_episodes, is_default)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    "4K-UHD",
                    "movie",
                    json.dumps(DEFAULT_MOVIE_QUALITIES[:4]),
                    "WEBDL-2160p",
                    1,
                    "prefer_packs",
                    2,
                    0,
                ),
            )

            conn.execute(
                """INSERT INTO quality_profiles
                   (name, kind, allowed_qualities_json, cutoff_quality, upgrade_allowed,
                    season_pack_preference, min_pack_episodes, is_default)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    "TV-1080p",
                    "show",
                    json.dumps(DEFAULT_SHOW_QUALITIES),
                    "WEBDL-1080p",
                    1,
                    "prefer_packs",
                    2,
                    1,
                ),
            )
            show_1080_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

            conn.execute(
                """INSERT INTO quality_profiles
                   (name, kind, allowed_qualities_json, cutoff_quality, upgrade_allowed,
                    season_pack_preference, min_pack_episodes, is_default)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    "Anime-1080p",
                    "show",
                    json.dumps(DEFAULT_SHOW_QUALITIES),
                    "Bluray-1080p",
                    1,
                    "only",
                    3,
                    0,
                ),
            )
            anime_1080_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

            has_libs = conn.execute("SELECT 1 FROM libraries LIMIT 1").fetchone()
            if not has_libs:
                conn.execute(
                    """INSERT INTO libraries
                       (name, kind, series_type, root_path, qbit_category, quality_profile_id,
                        folder_template, naming_template, season_folder_template, is_default)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        "Movies",
                        "movie",
                        "standard",
                        "/media/movies",
                        "movies",
                        movie_1080_id,
                        "{Movie CleanTitle} ({Release Year}) {tmdb-{TmdbId}}",
                        "{Movie CleanTitle} ({Release Year}) [{Quality Title}]",
                        "",
                        1,
                    ),
                )
                conn.execute(
                    """INSERT INTO libraries
                       (name, kind, series_type, root_path, qbit_category, quality_profile_id,
                        folder_template, naming_template, season_folder_template, is_default)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        "TV Shows",
                        "show",
                        "standard",
                        "/media/tv",
                        "tv",
                        show_1080_id,
                        "{Series CleanTitle} ({Series Year}) {tmdb-{TmdbId}}",
                        "{Series CleanTitle} - S{Season:00}E{Episode:00} - {Episode CleanTitle} [{Quality Title}]",
                        "Season {Season:00}",
                        1,
                    ),
                )
                conn.execute(
                    """INSERT INTO libraries
                       (name, kind, series_type, root_path, qbit_category, quality_profile_id,
                        folder_template, naming_template, season_folder_template, is_default)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        "Anime",
                        "show",
                        "anime",
                        "/media/anime",
                        "anime",
                        anime_1080_id,
                        "{Series CleanTitle} ({Series Year}) {tvdb-{TvdbId}}",
                        "{Series CleanTitle} - S{Season:00}E{Episode:00} - {Absolute:000} - {Episode CleanTitle} [{Quality Title}]",
                        "Season {Season:00}",
                        0,
                    ),
                )

    # ── Metadata cache helpers ──────────────────────────────────────────────

    def cache_get(self, key: str) -> Any | None:
        now = time.time()
        with self.read() as conn:
            row = conn.execute(
                "SELECT payload_json, expires_at FROM metadata_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
        if not row or float(row["expires_at"]) < now:
            return None
        try:
            return json.loads(row["payload_json"])
        except ValueError:
            return None

    def cache_set(self, key: str, payload: Any, ttl_seconds: int = 21600) -> None:
        expires = time.time() + max(60, ttl_seconds)
        raw = json.dumps(payload)
        with self.write() as conn:
            conn.execute(
                """INSERT INTO metadata_cache (cache_key, payload_json, expires_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(cache_key) DO UPDATE SET payload_json=excluded.payload_json,
                                                        expires_at=excluded.expires_at""",
                (key, raw, expires),
            )

    def cache_prune(self) -> int:
        with self.write() as conn:
            cur = conn.execute("DELETE FROM metadata_cache WHERE expires_at < ?", (time.time(),))
            return cur.rowcount

    # ── Job run audit helpers ───────────────────────────────────────────────

    def record_job_start(self, job_name: str) -> int:
        with self.write() as conn:
            cur = conn.execute(
                "INSERT INTO job_runs (job_name, status) VALUES (?, 'running')",
                (job_name,),
            )
            return int(cur.lastrowid)

    def record_job_finish(
        self, run_id: int, status: str, summary: str = "", details: dict[str, Any] | None = None
    ) -> None:
        with self.write() as conn:
            conn.execute(
                """UPDATE job_runs
                   SET status = ?, summary = ?, details_json = ?, finished_at = datetime('now')
                   WHERE id = ?""",
                (status, summary, json.dumps(details or {}), run_id),
            )
            # Keep last 200 job runs so the DB never bloats
            conn.execute(
                "DELETE FROM job_runs WHERE id NOT IN (SELECT id FROM job_runs ORDER BY id DESC LIMIT 200)"
            )


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}
