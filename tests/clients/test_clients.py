"""Mocked httpx tests for TMDB, TVDB v4, Prowlarr, qBittorrent, and Plex clients."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from backend.clients.plex import PlexClient
from backend.clients.prowlarr import ProwlarrClient, build_search_queries
from backend.clients.qbittorrent import QBittorrentClient, extract_magnet_hash, map_torrent_path
from backend.clients.tmdb import TMDBClient
from backend.clients.tvdb import TVDBClient
from backend.config import SettingsStore
from backend.crypto import CryptoBox
from backend.db import Database


@pytest.fixture()
def env(tmp_path: Path):
    db = Database(tmp_path / "commissary.db")
    crypto = CryptoBox(tmp_path / ".key")
    settings = SettingsStore(db, crypto)
    settings.set("tmdb.api_key", "tmdb-k")
    settings.set("tvdb.api_key", "tvdb-k")
    settings.set("prowlarr.url", "http://prowlarr.local:9696")
    settings.set("prowlarr.api_key", "prow-k")
    settings.set("qbittorrent.url", "http://qbit.local:8080")
    settings.set("qbittorrent.username", "admin")
    settings.set("qbittorrent.password", "pass")
    settings.set("plex.url", "http://plex.local:32400")
    settings.set("plex.token", "plex-tok")
    settings.set("plex.machine_id", "mach-1")
    return db, settings


async def test_tmdb_strict_match_and_search(env):
    db, settings = env

    def handler(req: httpx.Request) -> httpx.Response:
        if "/find/tt7889242" in req.url.path:
            return httpx.Response(200, json={"movie_results": [{"id": 463022}]})
        if "/search/movie" in req.url.path:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"id": 1226863, "title": "The Super Mario Galaxy Movie", "release_date": "2026-04-01"},
                        {"id": 463022, "title": "The Super", "release_date": "2018-11-08"},
                    ]
                },
            )
        return httpx.Response(200, json={"results": [], "total_pages": 1})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = TMDBClient(settings, db, http=http)
        assert await client.match_strict("movie", "The Super", 2018, imdb_id="tt7889242") == 463022
        assert await client.match_strict("movie", "The Super", 2018) == 463022
        # Never picks Mario for "The Super" when year is 2025
        assert await client.match_strict("movie", "The Super", 2025) is None


async def test_tvdb_v4_login_and_sync_numbering(env):
    db, settings = env
    with db.write() as conn:
        cur = conn.execute(
            "INSERT INTO shows (tmdb_id, tvdb_id, title, year, numbering_source) VALUES (37854, 81797, 'One Piece', 1999, 'tvdb')"
        )
        show_id = int(cur.lastrowid)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/login"):
            return httpx.Response(200, json={"data": {"token": "jwt-123"}})
        if "/series/81797/episodes/default" in req.url.path:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "episodes": [
                            {"seasonNumber": 1, "number": 1, "absoluteNumber": 1, "name": "I'm Luffy!", "aired": "1999-10-20"},
                            {"seasonNumber": 1, "number": 2, "absoluteNumber": None, "name": "Zoro", "aired": "1999-11-17"},
                        ]
                    },
                    "links": {"next": None},
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        tvdb = TVDBClient(settings, db, http=http)
        count = await tvdb.sync_show_numbering(show_id, 81797)
        assert count == 2

    with db.read() as conn:
        rows = conn.execute("SELECT season_number, episode_number, absolute_number FROM episodes WHERE show_id=? ORDER BY episode_number", (show_id,)).fetchall()
    assert [(r["season_number"], r["episode_number"], r["absolute_number"]) for r in rows] == [(1, 1, 1), (1, 2, 2)]


async def test_prowlarr_search_and_rss(env):
    _, settings = env

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/api/v1/search"):
            return httpx.Response(
                200,
                json=[
                    {
                        "protocol": "torrent",
                        "title": "Silo.S02E01.1080p.WEB-DL-NTb",
                        "guid": "g1",
                        "downloadUrl": "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567",
                        "infoUrl": "https://tracker.example/t/1",
                        "indexer": "MockTracker",
                        "size": 2_000_000_000,
                        "seeders": 42,
                        "leechers": 3,
                    },
                    {
                        "protocol": "usenet",
                        "title": "Silo.S02E01.NZB",
                        "guid": "g2",
                        "downloadUrl": "http://nzb/1",
                    },
                ],
            )
        return httpx.Response(200, json={"version": "1.25.0"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        prow = ProwlarrClient(settings, http=http)
        hits = await prow.search("episode", "Silo", season=2, episode=1)
        assert len(hits) == 1
        assert hits[0]["indexer"] == "MockTracker"
        assert hits[0]["info_url"] == "https://tracker.example/t/1"

        rss = await prow.fetch_rss()
        assert len(rss) == 1


async def test_qbittorrent_add_list_files_and_path_mapping(env, tmp_path: Path):
    _, settings = env
    mag = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"
    assert extract_magnet_hash(mag) == "0123456789abcdef0123456789abcdef01234567"

    dl_file = tmp_path / "downloads" / "tv" / "Silo.S02E01.mkv"
    dl_file.parent.mkdir(parents=True)
    dl_file.write_bytes(b"abc")
    mapped = map_torrent_path(
        "/remote/tv/Silo.S02E01.mkv",
        mapping_from="/remote",
        mapping_to=str(tmp_path / "downloads"),
    )
    assert mapped == str(dl_file).replace("\\", "/") or Path(mapped) == dl_file

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/auth/login"):
            return httpx.Response(200, text="Ok.")
        if req.url.path.endswith("/torrents/add"):
            return httpx.Response(200, text="Ok.")
        if req.url.path.endswith("/torrents/files"):
            return httpx.Response(200, json=[{"name": "Silo.S02E01.mkv"}])
        if req.url.path.endswith("/torrents/info"):
            return httpx.Response(
                200,
                json=[{"hash": "0123456789abcdef0123456789abcdef01234567", "name": "Silo.S02E01", "state": "uploading", "progress": 1.0, "size": 1000}],
            )
        return httpx.Response(200, text="v5.0.0")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        qbit = QBittorrentClient(settings, http=http)
        h = await qbit.add_torrent(mag, category="tv")
        assert h == "0123456789abcdef0123456789abcdef01234567"
        files = await qbit.list_files(h)
        assert files == ["Silo.S02E01.mkv"]
        torrents = await qbit.list_torrents(hashes=[h])
        assert torrents[0]["state"] == "completed"

    # qBittorrent 5.2+ returns 204 No Content on login
    def qbit_52_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/auth/login"):
            return httpx.Response(204)
        return httpx.Response(200, text="v5.2.3")

    async with httpx.AsyncClient(transport=httpx.MockTransport(qbit_52_handler)) as http52:
        qbit52 = QBittorrentClient(settings, http=http52)
        ok, msg = await qbit52.test_connection()
        assert ok is True and "v5.2.3" in msg


async def test_plex_oauth_and_scan(env):
    _, settings = env

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/v2/user"):
            return httpx.Response(200, json={"id": 42, "username": "alice", "thumb": "https://img/a.png"})
        if req.url.path.endswith("/v2/resources"):
            return httpx.Response(200, json=[{"clientIdentifier": "mach-1", "owned": False}])
        if req.url.path.endswith("/library/sections/1/all"):
            return httpx.Response(
                200,
                json={
                    "MediaContainer": {
                        "Metadata": [
                            {
                                "ratingKey": "101",
                                "title": "Dune",
                                "year": 2021,
                                "Guid": [{"id": "tmdb://438631"}, {"id": "imdb://tt1160419"}],
                                "Media": [{"videoResolution": "4k", "Part": [{"file": "/media/movies/Dune.mkv", "size": 5000}]}],
                            }
                        ]
                    }
                },
            )
        return httpx.Response(200, json={"MediaContainer": {"friendlyName": "MyPlex", "machineIdentifier": "mach-1"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        plex = PlexClient(settings, http=http)
        acc = await plex.resolve_account("user-tok")
        assert acc.username == "alice" and acc.has_server_access is True and acc.is_owner is False
        movies = await plex.scan_movies("1")
        assert len(movies) == 1 and movies[0]["tmdb_id"] == 438631 and movies[0]["resolution"] == "2160p"


def test_prowlarr_all_seasons_query_builder():
    qs = build_search_queries("season", "Breaking Bad", season=None, tvdb_id=81189)
    queries = [q["query"] for q in qs]
    assert "{TvdbId:81189}" in queries
    assert "Breaking Bad Complete" in queries
    assert "Breaking Bad" in queries

