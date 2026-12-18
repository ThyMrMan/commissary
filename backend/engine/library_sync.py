"""Plex library synchronization into the thin local SQLite index."""

from __future__ import annotations

from typing import Any

from backend.clients.plex import PlexClient
from backend.clients.tmdb import TMDBClient
from backend.clients.tvdb import TVDBClient
from backend.db import Database


async def sync_plex_libraries(
    db: Database,
    plex: PlexClient,
    tmdb: TMDBClient,
    tvdb: TVDBClient,
) -> dict[str, Any]:
    """Scan all configured Plex sections and update movies, shows, episodes, and fulfilled requests."""
    if not plex.configured:
        return {"status": "skipped", "reason": "Plex is not configured"}

    with db.read() as conn:
        libs = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM libraries WHERE plex_section_key != '' ORDER BY id ASC"
            ).fetchall()
        ]

    if not libs:
        return {"status": "skipped", "reason": "No libraries linked to Plex sections"}

    movies_synced = 0
    shows_synced = 0
    episodes_synced = 0

    for lib in libs:
        lib_id = int(lib["id"])
        sec_key = str(lib["plex_section_key"])
        if lib["kind"] == "movie":
            items = await plex.scan_movies(sec_key)
            for item in items:
                tmdb_id = item.get("tmdb_id")
                if tmdb_id is None and tmdb.configured:
                    tmdb_id = await tmdb.match_strict(
                        "movie", item["title"], item.get("year"), imdb_id=item.get("imdb_id")
                    )
                with db.write() as conn:
                    existing = None
                    if item.get("plex_rating_key"):
                        existing = conn.execute(
                            "SELECT id FROM movies WHERE plex_rating_key = ? AND library_id = ?",
                            (item["plex_rating_key"], lib_id),
                        ).fetchone()
                    if not existing and tmdb_id is not None:
                        existing = conn.execute(
                            "SELECT id FROM movies WHERE tmdb_id = ? AND library_id = ?",
                            (tmdb_id, lib_id),
                        ).fetchone()
                    q_label = f"WEBDL-{item['resolution']}" if item.get("resolution") else None
                    if existing:
                        conn.execute(
                            """UPDATE movies SET
                               tmdb_id = COALESCE(?, tmdb_id),
                               imdb_id = COALESCE(?, imdb_id),
                               plex_rating_key = COALESCE(?, plex_rating_key),
                               title = ?, year = COALESCE(?, year),
                               overview = CASE WHEN ? != '' THEN ? ELSE overview END,
                               runtime_minutes = COALESCE(?, runtime_minutes),
                               has_file = ?, file_path = ?, resolution = COALESCE(?, resolution),
                               quality_label = COALESCE(quality_label, ?),
                               size_bytes = ?, updated_at = datetime('now')
                               WHERE id = ?""",
                            (
                                tmdb_id,
                                item.get("imdb_id"),
                                item.get("plex_rating_key"),
                                item["title"],
                                item.get("year"),
                                item.get("overview") or "",
                                item.get("overview") or "",
                                item.get("runtime_minutes"),
                                1 if item.get("file_path") else 0,
                                item.get("file_path"),
                                item.get("resolution"),
                                q_label,
                                int(item.get("size_bytes") or 0),
                                existing["id"],
                            ),
                        )
                    else:
                        conn.execute(
                            """INSERT INTO movies
                               (tmdb_id, imdb_id, plex_rating_key, library_id, title, original_title,
                                year, overview, runtime_minutes, has_file, file_path, resolution,
                                quality_label, size_bytes)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                tmdb_id,
                                item.get("imdb_id"),
                                item.get("plex_rating_key"),
                                lib_id,
                                item["title"],
                                item.get("original_title"),
                                item.get("year"),
                                item.get("overview") or "",
                                item.get("runtime_minutes"),
                                1 if item.get("file_path") else 0,
                                item.get("file_path"),
                                item.get("resolution"),
                                q_label,
                                int(item.get("size_bytes") or 0),
                            ),
                        )
                    if tmdb_id and item.get("file_path"):
                        conn.execute(
                            "UPDATE requests SET status='available', updated_at=datetime('now') WHERE kind='movie' AND tmdb_id=? AND status='approved'",
                            (tmdb_id,),
                        )
                movies_synced += 1
        else:
            shows = await plex.scan_shows(sec_key)
            for s in shows:
                tmdb_id = s.get("tmdb_id")
                if tmdb_id is None and tmdb.configured:
                    tmdb_id = await tmdb.match_strict(
                        "show",
                        s["title"],
                        s.get("year"),
                        imdb_id=s.get("imdb_id"),
                        tvdb_id=s.get("tvdb_id"),
                    )
                with db.write() as conn:
                    # Adopt pre-owned title_overrides if present
                    ovr = (
                        conn.execute(
                            "SELECT * FROM title_overrides WHERE kind='show' AND tmdb_id=?",
                            (tmdb_id,),
                        ).fetchone()
                        if tmdb_id
                        else None
                    )
                    series_type = (ovr["series_type"] if ovr and ovr["series_type"] else None) or lib["series_type"]
                    num_src = (ovr["numbering_source"] if ovr and ovr["numbering_source"] else None) or (
                        "tvdb" if series_type == "anime" and tvdb.configured and s.get("tvdb_id") else "tmdb"
                    )
                    existing = None
                    if s.get("plex_rating_key"):
                        existing = conn.execute(
                            "SELECT id FROM shows WHERE plex_rating_key = ? AND library_id = ?",
                            (s["plex_rating_key"], lib_id),
                        ).fetchone()
                    if not existing and tmdb_id is not None:
                        existing = conn.execute(
                            "SELECT id FROM shows WHERE tmdb_id = ? AND library_id = ?",
                            (tmdb_id, lib_id),
                        ).fetchone()
                    if existing:
                        show_id = int(existing["id"])
                        conn.execute(
                            """UPDATE shows SET
                               tmdb_id = COALESCE(?, tmdb_id),
                               tvdb_id = COALESCE(?, tvdb_id),
                               imdb_id = COALESCE(?, imdb_id),
                               plex_rating_key = COALESCE(?, plex_rating_key),
                               title = ?, year = COALESCE(?, year),
                               series_type = ?, numbering_source = ?,
                               updated_at = datetime('now')
                               WHERE id = ?""",
                            (
                                tmdb_id,
                                s.get("tvdb_id"),
                                s.get("imdb_id"),
                                s.get("plex_rating_key"),
                                s["title"],
                                s.get("year"),
                                series_type,
                                num_src,
                                show_id,
                            ),
                        )
                    else:
                        cur = conn.execute(
                            """INSERT INTO shows
                               (tmdb_id, tvdb_id, imdb_id, plex_rating_key, library_id, title,
                                original_title, year, overview, series_type, numbering_source)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                tmdb_id,
                                s.get("tvdb_id"),
                                s.get("imdb_id"),
                                s.get("plex_rating_key"),
                                lib_id,
                                s["title"],
                                s.get("original_title"),
                                s.get("year"),
                                s.get("overview") or "",
                                series_type,
                                num_src,
                            ),
                        )
                        show_id = int(cur.lastrowid)

                    for ep in s.get("episodes") or []:
                        q_label = f"WEBDL-{ep['resolution']}" if ep.get("resolution") else None
                        conn.execute(
                            """INSERT INTO episodes
                               (show_id, season_number, episode_number, title, air_date,
                                runtime_minutes, has_file, file_path, resolution, quality_label, size_bytes)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                               ON CONFLICT(show_id, season_number, episode_number) DO UPDATE SET
                                   title = CASE WHEN excluded.title != '' THEN excluded.title ELSE episodes.title END,
                                   air_date = CASE WHEN excluded.air_date != '' THEN excluded.air_date ELSE episodes.air_date END,
                                   has_file = excluded.has_file,
                                   file_path = excluded.file_path,
                                   resolution = COALESCE(excluded.resolution, episodes.resolution),
                                   quality_label = COALESCE(episodes.quality_label, excluded.quality_label),
                                   size_bytes = excluded.size_bytes,
                                   updated_at = datetime('now')""",
                            (
                                show_id,
                                ep["season_number"],
                                ep["episode_number"],
                                ep.get("title") or "",
                                ep.get("air_date") or "",
                                ep.get("runtime_minutes"),
                                1 if ep.get("file_path") else 0,
                                ep.get("file_path"),
                                ep.get("resolution"),
                                q_label,
                                int(ep.get("size_bytes") or 0),
                            ),
                        )
                        episodes_synced += 1

                if tvdb.configured and s.get("tvdb_id") and num_src == "tvdb":
                    try:
                        await tvdb.sync_show_numbering(show_id, int(s["tvdb_id"]))
                    except Exception:
                        pass
                shows_synced += 1

    return {
        "status": "completed",
        "movies": movies_synced,
        "shows": shows_synced,
        "episodes": episodes_synced,
    }
