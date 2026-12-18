"""Integration tests for acquisition drain, RSS sync, download monitor, manual import, and SoulSync migration."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import httpx
import pytest

from backend.clients.plex import PlexClient
from backend.clients.prowlarr import ProwlarrClient
from backend.clients.qbittorrent import QBittorrentClient
from backend.clients.tmdb import TMDBClient
from backend.clients.tvdb import TVDBClient
from backend.config import SettingsStore
from backend.crypto import CryptoBox
from backend.db import Database
from backend.engine.acquisition import (
    active_download_keys,
    enqueue_candidate,
    is_episode_due,
    run_rss_sync,
    run_wishlist_drain,
)
from backend.engine.download_monitor import DownloadMonitor
from backend.engine.events import EventBus
from backend.engine.manual_import import preview_manual_import, run_manual_import
from backend.engine.show_monitor import sync_monitored_shows
from backend.migrate_soulsync import import_from_soulsync_db


@pytest.fixture()
def stack(tmp_path: Path):
    db = Database(tmp_path / "commissary.db")
    crypto = CryptoBox(tmp_path / ".key")
    settings = SettingsStore(db, crypto)
    settings.set("prowlarr.url", "http://prow.local")
    settings.set("prowlarr.api_key", "pk")
    settings.set("qbittorrent.url", "http://qbit.local")
    settings.set("qbittorrent.seed_ratio_goal", 1.0)
    settings.set("import.min_free_gb", 0.0)
    settings.set("plex.url", "http://plex.local")
    settings.set("plex.token", "pt")
    dl_dir = tmp_path / "downloads"
    media_dir = tmp_path / "media"
    dl_dir.mkdir()
    media_dir.mkdir()
    settings.set("qbittorrent.download_paths", [str(dl_dir)])

    with db.write() as conn:
        conn.execute(
            "UPDATE libraries SET root_path=?, plex_section_key='1' WHERE kind='movie'",
            (str(media_dir / "movies"),),
        )
        conn.execute(
            "UPDATE libraries SET root_path=?, plex_section_key='2' WHERE kind='show' AND series_type='standard'",
            (str(media_dir / "tv"),),
        )
        conn.execute(
            "UPDATE libraries SET root_path=?, plex_section_key='3' WHERE kind='show' AND series_type='anime'",
            (str(media_dir / "anime"),),
        )
    return db, settings, dl_dir, media_dir


async def test_full_grab_settle_import_and_seed_cleanup(stack):
    db, settings, dl_dir, media_dir = stack
    movie_hash = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    src_file = dl_dir / "Dune.Part.Two.2024.1080p.WEB-DL-NTb.mkv"
    src_file.write_bytes(b"movie payload bytes" * 50)

    with db.write() as conn:
        conn.execute(
            "INSERT INTO wishlist (kind, tmdb_id, title, year, status) VALUES ('movie', 693134, 'Dune: Part Two', 2024, 'wanted')"
        )

    state = {"ratio": 0.2, "removed": False, "plex_refreshed": False}

    def prow_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {
                    "protocol": "torrent",
                    "title": "Dune.Part.Two.2024.1080p.WEB-DL-NTb",
                    "guid": "g-dune",
                    "downloadUrl": f"magnet:?xt=urn:btih:{movie_hash}",
                    "indexer": "MockIdx",
                    "infoUrl": "https://idx/dune",
                    "size": 5_000_000_000,
                    "seeders": 25,
                }
            ],
        )

    def qbit_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/auth/login") or req.url.path.endswith("/torrents/add"):
            return httpx.Response(200, text="Ok.")
        if req.url.path.endswith("/torrents/files"):
            return httpx.Response(200, json=[{"name": src_file.name}])
        if req.url.path.endswith("/torrents/info"):
            return httpx.Response(
                200,
                json=[
                    {
                        "hash": movie_hash,
                        "name": src_file.name,
                        "state": "uploading",
                        "progress": 1.0,
                        "size": src_file.stat().st_size,
                        "ratio": state["ratio"],
                        "seeding_time": 100,
                        "content_path": str(src_file),
                    }
                ],
            )
        if req.url.path.endswith("/torrents/delete"):
            state["removed"] = True
            return httpx.Response(200, text="Ok.")
        return httpx.Response(200, text="Ok.")

    def plex_handler(req: httpx.Request) -> httpx.Response:
        if "/refresh" in req.url.path:
            state["plex_refreshed"] = True
        return httpx.Response(200, json={})

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(prow_handler)) as p_http,
        httpx.AsyncClient(transport=httpx.MockTransport(qbit_handler)) as q_http,
        httpx.AsyncClient(transport=httpx.MockTransport(plex_handler)) as x_http,
    ):
        prow = ProwlarrClient(settings, http=p_http)
        qbit = QBittorrentClient(settings, http=q_http)
        plex = PlexClient(settings, http=x_http)
        tmdb = TMDBClient(settings, db)
        events = EventBus()

        drain_res = await run_wishlist_drain(db, settings, prow, qbit, tmdb)
        assert drain_res["grabbed"] == 1

        mon = DownloadMonitor(db, settings, qbit, plex, events)
        # Tick 1: enters settling (1st snapshot)
        t1 = await mon.tick()
        assert t1["imported"] == 0
        # Tick 2: settles -> imports -> transitions to seeding + refreshes Plex
        t2 = await mon.tick()
        assert t2["imported"] == 1
        assert state["plex_refreshed"] is True
        assert list((media_dir / "movies").rglob("*.mkv"))

        # Tick 3: seeding goal reached -> removes torrent & marks completed
        state["ratio"] = 1.5
        t3 = await mon.tick()
        assert t3["cleaned"] == 1
        assert state["removed"] is True


async def test_rar_only_torrent_refused_and_blocklisted(stack):
    db, settings, _, _ = stack
    bad_hash = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    with db.write() as conn:
        conn.execute(
            """INSERT INTO downloads (kind, tmdb_id, release_title, qbit_hash, status)
               VALUES ('movie', 100, 'Bad.RAR.Movie.2024.1080p', ?, 'downloading')""",
            (bad_hash,),
        )

    removed = []

    def qbit_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/auth/login"):
            return httpx.Response(200, text="Ok.")
        if req.url.path.endswith("/torrents/info"):
            return httpx.Response(
                200, json=[{"hash": bad_hash, "name": "Bad.RAR", "state": "downloading", "progress": 0.2, "dlspeed": 1000}]
            )
        if req.url.path.endswith("/torrents/files"):
            return httpx.Response(200, json=[{"name": "movie.part01.rar"}, {"name": "movie.r00"}])
        if req.url.path.endswith("/torrents/delete"):
            removed.append(bad_hash)
            return httpx.Response(200, text="Ok.")
        return httpx.Response(200, text="Ok.")

    async with httpx.AsyncClient(transport=httpx.MockTransport(qbit_handler)) as q_http:
        qbit = QBittorrentClient(settings, http=q_http)
        plex = PlexClient(settings)
        mon = DownloadMonitor(db, settings, qbit, plex, EventBus())
        res = await mon.tick()
        assert res["failed"] == 1
        assert removed == [bad_hash]

    with db.read() as conn:
        bl = conn.execute("SELECT release_title FROM release_blocklist").fetchall()
        assert len(bl) == 1 and bl[0]["release_title"] == "Bad.RAR.Movie.2024.1080p"


async def test_rss_grabs_season_pack_and_holds_only_show(stack):
    db, settings, _, _ = stack
    pack_hash = "cccccccccccccccccccccccccccccccccccccccc"
    with db.write() as conn:
        for ep in (1, 2, 3):
            conn.execute(
                """INSERT INTO wishlist (kind, tmdb_id, title, year, season_number, episode_number, air_date, status)
                   VALUES ('episode', 9, 'Silo', 2023, 2, ?, '2025-01-01', 'wanted')""",
                (ep,),
            )

    def prow_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {
                    "protocol": "torrent",
                    "title": "Silo.S02.1080p.WEB-DL-NTb",
                    "guid": "g-pack",
                    "downloadUrl": f"magnet:?xt=urn:btih:{pack_hash}",
                    "indexer": "MockIdx",
                    "size": 15_000_000_000,
                    "seeders": 40,
                },
                {
                    "protocol": "torrent",
                    "title": "Silo.S02E01.1080p.WEB-DL-NTb",
                    "guid": "g-ep1",
                    "downloadUrl": "magnet:?xt=urn:btih:dddddddddddddddddddddddddddddddddddddddd",
                    "indexer": "MockIdx",
                    "size": 2_000_000_000,
                    "seeders": 40,
                },
            ],
        )

    def qbit_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="Ok.")

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(prow_handler)) as p_http,
        httpx.AsyncClient(transport=httpx.MockTransport(qbit_handler)) as q_http,
    ):
        res = await run_rss_sync(db, settings, ProwlarrClient(settings, http=p_http), QBittorrentClient(settings, http=q_http))
        assert res["grabbed"] == 1
    with db.read() as conn:
        dls = conn.execute("SELECT kind, release_title FROM downloads").fetchall()
        assert len(dls) == 1 and dls[0]["kind"] == "season"


async def test_manual_import_fansub_folder(stack):
    db, settings, dl_dir, media_dir = stack
    with db.write() as conn:
        anime_lib = conn.execute("SELECT id FROM libraries WHERE series_type='anime'").fetchone()["id"]
        cur = conn.execute(
            "INSERT INTO shows (tmdb_id, tvdb_id, library_id, title, year, series_type) VALUES (37854, 81797, ?, 'One Piece', 1999, 'anime')",
            (anime_lib,),
        )
        sid = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO episodes (show_id, season_number, episode_number, absolute_number, title) VALUES (?, 20, 179, 1071, 'Peak')",
            (sid,),
        )

    folder = dl_dir / "OnePieceBatch"
    folder.mkdir()
    ep_file = folder / "[SubsPlease] One Piece - 1071 (1080p).mkv"
    ep_file.write_bytes(b"anime bytes" * 50)

    previews = preview_manual_import(
        db,
        source_path=str(folder),
        scope="show",
        library_id=anime_lib,
        tmdb_id=37854,
        title="One Piece",
        year=1999,
        tvdb_id=81797,
    )
    assert len(previews) == 1
    assert previews[0]["season"] == 20 and previews[0]["episode"] == 179
    assert "S20E179 - 1071" in previews[0]["plan"]["dest_path"]

    plex = PlexClient(settings)
    res = await run_manual_import(db, settings, plex, items=previews, library_id=anime_lib)
    assert res["imported"] == 1
    assert list((media_dir / "anime").rglob("*.mkv"))


def test_soulsync_video_db_migration(tmp_path: Path):
    # Create a mock legacy SoulSync video_library.db
    legacy = tmp_path / "video_library.db"
    conn = sqlite3.connect(str(legacy))
    conn.executescript(
        """
        CREATE TABLE video_libraries (
            id INTEGER PRIMARY KEY, kind TEXT, name TEXT, path TEXT,
            enabled INTEGER, is_default INTEGER, options TEXT
        );
        CREATE TABLE video_title_overrides (
            kind TEXT, tmdb_id INTEGER, aka_titles TEXT, series_type TEXT, season_pack_mode TEXT
        );
        CREATE TABLE video_wishlist (
            id INTEGER PRIMARY KEY, kind TEXT, tmdb_id INTEGER, title TEXT, year INTEGER,
            poster_url TEXT, season_number INTEGER, episode_number INTEGER, air_date TEXT, status TEXT
        );
        CREATE TABLE video_settings (key TEXT PRIMARY KEY, value TEXT);
        """
    )
    conn.execute(
        "INSERT INTO video_libraries VALUES (10, 'movie', '4K Movies', '/media/movies-4k', 1, 0, ?)",
        (json.dumps({"qbit_category": "movies-4k"}),),
    )
    conn.execute(
        "INSERT INTO video_title_overrides VALUES ('show', 9, ?, 'standard', 'only')",
        (json.dumps(["Wool"]),),
    )
    conn.execute(
        "INSERT INTO video_wishlist VALUES (1, 'movie', 693134, 'Dune: Part Two', 2024, NULL, NULL, NULL, NULL, 'wanted')"
    )
    conn.execute(
        "INSERT INTO video_wishlist VALUES (2, 'video', 999, 'YT Video Skipped', 2024, NULL, NULL, NULL, NULL, 'wanted')"
    )
    conn.execute("INSERT INTO video_settings VALUES ('plex_url', 'http://192.168.1.5:32400')")
    conn.commit()
    conn.close()

    target_db = Database(tmp_path / "commissary_v2.db")
    settings = SettingsStore(target_db, CryptoBox(tmp_path / ".key"))
    res = import_from_soulsync_db(target_db, settings, legacy)
    assert res["ok"] is True
    assert res["imported"]["libraries"] == 1
    assert res["imported"]["title_overrides"] == 1
    assert res["imported"]["wishlist"] == 1  # YouTube 'video' row skipped!
    assert settings.get("plex.url") == "http://192.168.1.5:32400"


async def test_unaired_episodes_skipped_and_monitored_shows_auto_enqueue(stack):
    db, settings, _, _ = stack
    settings.set("tmdb.api_key", "tmdb-test-key")
    assert is_episode_due("2025-01-01", today="2026-12-18") is True
    assert is_episode_due("2099-01-01", today="2026-12-18") is False
    assert is_episode_due("", today="2026-12-18") is True

    # Seed an ongoing monitored show (owns S02E01), an ended monitored show, and an unmonitored show
    with db.write() as conn:
        tv_id = conn.execute("SELECT id FROM libraries WHERE kind='show' AND series_type='standard'").fetchone()["id"]
        c1 = conn.execute(
            "INSERT INTO shows (tmdb_id, library_id, title, year, status, monitored) VALUES (901, ?, 'Ongoing Show', 2024, 'Returning Series', 1)",
            (tv_id,),
        )
        ongoing_id = int(c1.lastrowid)
        conn.execute(
            "INSERT INTO episodes (show_id, season_number, episode_number, title, air_date, has_file) VALUES (?, 2, 1, 'Ep 1', '2026-12-01', 1)",
            (ongoing_id,),
        )
        conn.execute(
            "INSERT INTO shows (tmdb_id, library_id, title, year, status, monitored) VALUES (902, ?, 'Finished Show', 2019, '', 1)",
            (tv_id,),
        )
        conn.execute(
            "INSERT INTO shows (tmdb_id, library_id, title, year, status, monitored) VALUES (903, ?, 'Ignored Show', 2024, 'Returning Series', 0)",
            (tv_id,),
        )

    def tmdb_handler(req: httpx.Request) -> httpx.Response:
        if "/tv/901/season/2" in req.url.path:
            return httpx.Response(
                200,
                json={
                    "episodes": [
                        {"season_number": 2, "episode_number": 1, "name": "Ep 1", "air_date": "2026-12-01"},
                        {"season_number": 2, "episode_number": 2, "name": "Ep 2", "air_date": "2026-12-15"},
                        {"season_number": 2, "episode_number": 3, "name": "Ep 3 Future", "air_date": "2099-01-01"},
                    ]
                },
            )
        if "/tv/901" in req.url.path:
            return httpx.Response(
                200,
                json={
                    "id": 901,
                    "name": "Ongoing Show",
                    "status": "Returning Series",
                    "seasons": [{"season_number": 1, "episode_count": 8}, {"season_number": 2, "episode_count": 3}],
                },
            )
        if "/tv/902" in req.url.path:
            return httpx.Response(
                200,
                json={
                    "id": 902,
                    "name": "Finished Show",
                    "status": "Ended",
                    "seasons": [{"season_number": 1, "episode_count": 10}],
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(tmdb_handler)) as t_http:
        tmdb = TMDBClient(settings, db, http=t_http)
        tvdb = TVDBClient(settings, db)
        res = await sync_monitored_shows(db, tmdb, tvdb, today="2026-12-18")
        assert res["shows_checked"] == 2  # unmonitored 903 skipped
        assert res["wishlist_added"] == 1  # only S02E02 (aired, missing) — S02E01 owned, S02E03 future, 902 Ended!

    with db.read() as conn:
        wl = [dict(r) for r in conn.execute("SELECT tmdb_id, season_number, episode_number FROM wishlist").fetchall()]
        assert wl == [{"tmdb_id": 901, "season_number": 2, "episode_number": 2}]
        ended_status = conn.execute("SELECT status FROM shows WHERE tmdb_id=902").fetchone()["status"]
        assert ended_status == "Ended"

    # Also verify wishlist_drain never searches Prowlarr for a future unaired episode
    with db.write() as conn:
        conn.execute("DELETE FROM wishlist")
        conn.execute(
            "INSERT INTO wishlist (kind, tmdb_id, title, year, season_number, episode_number, air_date, status) VALUES ('episode', 901, 'Ongoing Show', 2024, 2, 3, '2099-01-01', 'wanted')"
        )
    prow_calls = []

    def prow_handler(req: httpx.Request) -> httpx.Response:
        prow_calls.append(str(req.url))
        return httpx.Response(200, json=[])

    async with httpx.AsyncClient(transport=httpx.MockTransport(prow_handler)) as p_http:
        drain = await run_wishlist_drain(
            db, settings, ProwlarrClient(settings, http=p_http), QBittorrentClient(settings), TMDBClient(settings, db)
        )
        assert drain["searched"] == 0 and prow_calls == []


async def test_complete_series_manual_grab_marks_all_seasons_grabbed_and_blocks_duplicates(stack):
    db, settings, _, _ = stack
    with db.write() as conn:
        tv_lib = conn.execute("SELECT id FROM libraries WHERE kind='show' AND series_type='standard'").fetchone()["id"]
        for s in range(1, 6):
            for e in (1, 2):
                conn.execute(
                    """INSERT INTO wishlist
                       (kind, tmdb_id, target_library_id, title, year, season_number, episode_number, status)
                       VALUES ('episode', 1438, ?, 'The Wire', 2002, ?, ?, 'wanted')""",
                    (tv_lib, s, e),
                )

    def qbit_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="Ok.")

    cand = {
        "title": "The Wire S01-05 COMPLETE BluRay REMUX 1080p AVC DTS-HD MA 5 1-MrO",
        "download_url": "magnet:?xt=urn:btih:eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
        "indexer": "TorrentLeech",
        "size_bytes": 566_000_000_000,
        "quality_label": "Remux-1080p",
    }
    ctx = {
        "source": "manual",
        "title": "The Wire",
        "year": 2002,
        "tmdb_id": 1438,
        "season_number": None,
        "target_library_id": tv_lib,
        "wishlist_ids": [],
    }

    async with httpx.AsyncClient(transport=httpx.MockTransport(qbit_handler)) as q_http:
        res = await enqueue_candidate(
            db, settings, QBittorrentClient(settings, http=q_http), cand, scope="season", context=ctx
        )
        assert res is not None

    # All 10 wishlisted episodes across Seasons 1-5 are marked 'grabbed'
    with db.read() as conn:
        statuses = {
            r["status"]
            for r in conn.execute("SELECT status FROM wishlist WHERE tmdb_id=1438").fetchall()
        }
        assert statuses == {"grabbed"}

    # active_download_keys covers Seasons 1..5 so wishlist_drain never grabs individual seasons
    keys = active_download_keys(db)
    for s in range(1, 6):
        assert ("season", "1438", s) in keys

    # Even if an episode is still wanted in S03, wishlist_drain skips it while S01-05 is active
    with db.write() as conn:
        conn.execute("UPDATE wishlist SET status='wanted' WHERE tmdb_id=1438 AND season_number=3")
    prow_calls = []

    def prow_handler(req: httpx.Request) -> httpx.Response:
        prow_calls.append(str(req.url))
        return httpx.Response(200, json=[])

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(prow_handler)) as p_http,
        httpx.AsyncClient(transport=httpx.MockTransport(qbit_handler)) as q_http,
    ):
        drain = await run_wishlist_drain(
            db,
            settings,
            ProwlarrClient(settings, http=p_http),
            QBittorrentClient(settings, http=q_http),
            TMDBClient(settings, db),
        )
        assert drain["searched"] == 0 and drain["grabbed"] == 0 and prow_calls == []


def test_recover_stuck_imports_and_mkdir_error_handling(stack, tmp_path: Path):
    from backend.domain.importer import execute_import

    db, settings, _, _ = stack
    with db.write() as conn:
        conn.execute(
            """INSERT INTO downloads (kind, tmdb_id, release_title, status, context_json)
               VALUES ('movie', 155, 'The.Dark.Knight.2008.1080p.mkv', 'importing', '{}')"""
        )

    monitor = DownloadMonitor(db, settings, QBittorrentClient(settings), PlexClient(settings), EventBus())
    assert monitor.recover_stuck_imports() == 1
    with db.read() as conn:
        st = conn.execute("SELECT status FROM downloads LIMIT 1").fetchone()["status"]
        assert st == "settling"

    # Destination parent is a regular file -> mkdir raises FileExistsError/OSError; execute_import must catch it
    src = tmp_path / "src.mkv"
    src.write_bytes(b"video bytes")
    blocker = tmp_path / "not_a_dir"
    blocker.write_bytes(b"x")
    res = execute_import(
        {"action": "import", "src_path": str(src), "dest_path": str(blocker / "sub" / "dest.mkv")},
        mode="hardlink",
    )
    assert res["ok"] is False
    assert "Import failed" in res["error"]



