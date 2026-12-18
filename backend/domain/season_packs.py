"""Season pack grouping, mode resolution, finished-season hold, and active-pack guard."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from typing import Any

VALID_PACK_PREFS = (
    "auto",
    "prefer",
    "prefer_packs",
    "prefer_episodes",
    "packs_only",
    "episodes_only",
    "never",
    "only",
)
HOLD_NOTE = "Waiting for a season pack (Season packs: only)"
DEFAULT_QUIET_DAYS = 14


def effective_pack_mode(
    show_pref: str | None,
    profile_pref: str | None,
    global_pack_first: bool = True,
    *,
    global_pref: str | None = None,
) -> str:
    """Resolve effective mode: prefer_packs | prefer_episodes | packs_only | episodes_only | only."""
    aliases = {"prefer": "prefer_packs", "never": "episodes_only"}
    valid = ("prefer_packs", "prefer_episodes", "packs_only", "episodes_only", "only")
    sp = aliases.get((show_pref or "auto").strip().lower(), (show_pref or "auto").strip().lower())
    if sp in valid:
        return sp
    pp = aliases.get((profile_pref or "auto").strip().lower(), (profile_pref or "auto").strip().lower())
    if pp in valid:
        return pp
    gp = aliases.get((global_pref or "auto").strip().lower(), (global_pref or "auto").strip().lower())
    if gp in valid:
        return gp
    return "prefer_packs" if global_pack_first else "episodes_only"


def season_finished(
    all_season_air_dates: list[str | None],
    *,
    today: str | None = None,
    quiet_days: int = DEFAULT_QUIET_DAYS,
) -> bool:
    """True only when every known episode in the season has an air date past quiet_days."""
    if not all_season_air_dates:
        return False
    parsed: list[dt.date] = []
    for raw in all_season_air_dates:
        s = str(raw or "")[:10]
        if len(s) != 10:
            return False
        try:
            parsed.append(dt.date.fromisoformat(s))
        except ValueError:
            return False
    today_d = dt.date.fromisoformat(today) if today else dt.date.today()
    return max(parsed) <= today_d - dt.timedelta(days=quiet_days)


def under_active_pack(tmdb_id: int, season_number: int | None, active_keys: Iterable[tuple[Any, ...]]) -> bool:
    keys = set(active_keys or ())
    if ("series", str(tmdb_id)) in keys:
        return True
    if season_number is None:
        return False
    return ("season", str(tmdb_id), int(season_number)) in keys


def build_season_pack_requests(
    episode_rows: list[dict[str, Any]],
    active_keys: set[tuple[Any, ...]],
    min_episodes: int = 2,
) -> list[dict[str, Any]]:
    """Group wanted episodes by (tmdb_id, target_library_id, season_number) into season pack tasks."""
    groups: dict[tuple[int, int | None, int], list[dict[str, Any]]] = {}
    for row in episode_rows:
        tmdb_id = int(row["tmdb_id"])
        season = row.get("season_number")
        if season is None or int(season) <= 0:
            continue
        if ("series", str(tmdb_id)) in active_keys or ("season", str(tmdb_id), int(season)) in active_keys:
            continue
        gkey = (tmdb_id, row.get("target_library_id"), int(season))
        groups.setdefault(gkey, []).append(row)

    packs: list[dict[str, Any]] = []
    for (tmdb_id, target_lib, season), rows in groups.items():
        if len(rows) < max(1, int(min_episodes)):
            continue
        first = rows[0]
        packs.append(
            {
                "kind": "season",
                "tmdb_id": tmdb_id,
                "target_library_id": target_lib,
                "title": first.get("title") or "",
                "year": first.get("year"),
                "season_number": season,
                "episode_number": None,
                "wishlist_ids": [r["id"] for r in rows if r.get("id") is not None],
                "pack_members": [(int(r["season_number"]), int(r["episode_number"])) for r in rows],
                "pack_rows": rows,
            }
        )
    return packs
