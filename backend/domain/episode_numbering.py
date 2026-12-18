"""Per-show TMDB vs. TVDB episode numbering and absolute/scene episode mapping."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class EpisodeNumbers:
    season: int
    episode: int
    absolute: int | None = None
    alt_season: int | None = None
    alt_episode: int | None = None


def resolve_episode_numbers(
    episode_row: dict[str, Any],
    *,
    numbering_source: str = "tmdb",
) -> EpisodeNumbers:
    """Resolve primary + alternate (season, episode) and absolute number for search & naming."""
    tmdb_s = int(episode_row["season_number"])
    tmdb_e = int(episode_row["episode_number"])
    tvdb_s = episode_row.get("tvdb_season")
    tvdb_e = episode_row.get("tvdb_episode")
    abs_num = episode_row.get("absolute_number")
    abs_int = int(abs_num) if abs_num not in (None, "") else None

    if numbering_source == "tvdb" and tvdb_s is not None and tvdb_e is not None:
        return EpisodeNumbers(
            season=int(tvdb_s),
            episode=int(tvdb_e),
            absolute=abs_int,
            alt_season=tmdb_s,
            alt_episode=tmdb_e,
        )
    return EpisodeNumbers(
        season=tmdb_s,
        episode=tmdb_e,
        absolute=abs_int,
        alt_season=int(tvdb_s) if tvdb_s is not None else None,
        alt_episode=int(tvdb_e) if tvdb_e is not None else None,
    )


def map_absolute_to_season_episode(
    episodes: list[dict[str, Any]], absolute_number: int
) -> tuple[int, int] | None:
    """Resolve a fansub absolute episode number to (season_number, episode_number)."""
    for ep in episodes:
        if ep.get("absolute_number") is not None and int(ep["absolute_number"]) == int(absolute_number):
            return int(ep["season_number"]), int(ep["episode_number"])
    # Fallback: cumulative order across seasons > 0
    ordered = sorted(
        (ep for ep in episodes if int(ep.get("season_number") or 0) > 0),
        key=lambda e: (int(e["season_number"]), int(e["episode_number"])),
    )
    if 1 <= absolute_number <= len(ordered):
        hit = ordered[absolute_number - 1]
        return int(hit["season_number"]), int(hit["episode_number"])
    return None
