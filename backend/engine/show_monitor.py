"""Periodic check for monitored ongoing/returning TV & Anime shows.

Fetches new episodes/seasons from TMDB (and TVDB when numbering_source='tvdb')
for monitored non-ended shows, and enqueues newly aired missing episodes into
the wishlist so RSS sync and wishlist drain grab them automatically.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from backend.clients.tmdb import TMDBClient
from backend.clients.tvdb import TVDBClient
from backend.db import Database

_ENDED_STATUSES = frozenset({"ended", "canceled", "cancelled"})


async def sync_monitored_shows(
    db: Database,
    tmdb: TMDBClient,
    tvdb: TVDBClient,
    *,
    today: str | None = None,
) -> dict[str, Any]:
    """Refresh active monitored shows and enqueue newly aired missing episodes."""
    if not tmdb.configured:
        return {"status": "skipped", "reason": "TMDB API key not configured"}

    today_str = today or dt.date.today().isoformat()

    with db.read() as conn:
        shows = [
            dict(r)
            for r in conn.execute(
                """SELECT * FROM shows
                   WHERE monitored = 1
                     AND tmdb_id IS NOT NULL
                     AND LOWER(COALESCE(status, '')) NOT IN ('ended', 'canceled', 'cancelled')
                   ORDER BY id ASC"""
            ).fetchall()
        ]

    shows_checked = 0
    episodes_synced = 0
    wishlist_added = 0

    for show in shows:
        show_id = int(show["id"])
        tmdb_id = int(show["tmdb_id"])
        try:
            details = await tmdb.show_details(tmdb_id)
        except Exception:
            continue

        shows_checked += 1
        status = str(details.get("status") or "").strip()
        tvdb_id = show.get("tvdb_id") or details.get("tvdb_id")

        with db.write() as conn:
            conn.execute(
                """UPDATE shows
                   SET status = CASE WHEN ? != '' THEN ? ELSE status END,
                       tvdb_id = COALESCE(tvdb_id, ?),
                       updated_at = datetime('now')
                   WHERE id = ?""",
                (status, status, tvdb_id, show_id),
            )

        # Skip auto-queuing backlog for shows TMDB reports as Ended / Canceled
        if status.lower() in _ENDED_STATUSES:
            continue

        # Sync TVDB episode numbering if the show uses TVDB ordering
        if show.get("numbering_source") == "tvdb" and tvdb.configured and tvdb_id:
            try:
                episodes_synced += await tvdb.sync_show_numbering(show_id, int(tvdb_id))
            except Exception:
                pass

        # Determine which seasons to inspect: highest owned season and any newer season
        with db.read() as conn:
            max_owned_row = conn.execute(
                "SELECT MAX(season_number) AS max_s FROM episodes WHERE show_id = ? AND has_file = 1 AND season_number > 0",
                (show_id,),
            ).fetchone()
        max_owned = int(max_owned_row["max_s"]) if max_owned_row and max_owned_row["max_s"] is not None else 0

        tmdb_seasons = sorted(
            {int(s["season_number"]) for s in (details.get("seasons") or []) if int(s.get("season_number") or 0) > 0}
        )
        if not tmdb_seasons:
            continue

        if max_owned > 0:
            seasons_to_check = [s for s in tmdb_seasons if s >= max_owned]
        else:
            seasons_to_check = [tmdb_seasons[-1]]

        for s_num in seasons_to_check:
            try:
                eps = await tmdb.season_episodes(tmdb_id, s_num)
            except Exception:
                continue
            with db.write() as conn:
                for ep in eps:
                    e_num = int(ep["episode_number"])
                    air = str(ep.get("air_date") or "")[:10]
                    conn.execute(
                        """INSERT INTO episodes
                           (show_id, season_number, episode_number, title, air_date, runtime_minutes)
                           VALUES (?, ?, ?, ?, ?, ?)
                           ON CONFLICT(show_id, season_number, episode_number) DO UPDATE SET
                               title = CASE WHEN episodes.title IS NULL OR episodes.title = '' THEN excluded.title ELSE episodes.title END,
                               air_date = CASE WHEN excluded.air_date != '' THEN excluded.air_date ELSE episodes.air_date END,
                               runtime_minutes = COALESCE(episodes.runtime_minutes, excluded.runtime_minutes),
                               updated_at = datetime('now')""",
                        (show_id, s_num, e_num, ep.get("title") or "", air, ep.get("runtime_minutes")),
                    )
                    episodes_synced += 1

                    # Queue only already-aired (or airing-today) missing monitored episodes
                    if not air or air > today_str:
                        continue
                    owned = conn.execute(
                        "SELECT has_file, monitored FROM episodes WHERE show_id=? AND season_number=? AND episode_number=?",
                        (show_id, s_num, e_num),
                    ).fetchone()
                    if owned and (owned["has_file"] or not owned["monitored"]):
                        continue
                    exists = conn.execute(
                        """SELECT 1 FROM wishlist
                           WHERE kind='episode' AND tmdb_id=? AND season_number=? AND episode_number=?
                             AND status IN ('wanted', 'grabbed', 'held', 'completed')""",
                        (tmdb_id, s_num, e_num),
                    ).fetchone()
                    if exists:
                        continue
                    conn.execute(
                        """INSERT INTO wishlist
                           (kind, tmdb_id, library_id, target_library_id, title, year, poster_url,
                            season_number, episode_number, air_date, status)
                           VALUES ('episode', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'wanted')""",
                        (
                            tmdb_id,
                            show_id,
                            show.get("library_id"),
                            show["title"],
                            show.get("year"),
                            show.get("poster_url"),
                            s_num,
                            e_num,
                            air,
                        ),
                    )
                    wishlist_added += 1

    return {
        "status": "completed",
        "shows_checked": shows_checked,
        "episodes_synced": episodes_synced,
        "wishlist_added": wishlist_added,
    }
