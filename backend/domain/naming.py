"""Sonarr/Radarr {Token} naming renderer and rename planner."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from backend.domain.naming_tokens import (
    TokenSet,
    clean_title,
    has_brace_tokens,
    render,
    strip_orphan_brackets,
    title_the,
)

DEFAULT_MOVIE_FOLDER = "{Movie CleanTitle} ({Release Year}) {tmdb-{TmdbId}}"
DEFAULT_MOVIE_FILE = "{Movie CleanTitle} ({Release Year}) [{Quality Title}]"
DEFAULT_SHOW_FOLDER = "{Series CleanTitle} ({Series Year}) {tmdb-{TmdbId}}"
DEFAULT_SEASON_FOLDER = "Season {Season:00}"
DEFAULT_EPISODE_FILE = "{Series CleanTitle} - S{Season:00}E{Episode:00} - {Episode CleanTitle} [{Quality Title}]"
DEFAULT_ANIME_FILE = "{Series CleanTitle} - S{Season:00}E{Episode:00} - {Absolute:000} - {Episode CleanTitle} [{Quality Title}]"

_EMPTY_ID_TAG = re.compile(
    r"[\(\[\{]\s*(?:tmdb|tvdb|imdb|anidb)(?:id)?\s*-\s*[\)\]\}]", re.I
)
_BAD_PATH_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def replace_colons(text: Any, mode: str = "smart") -> str:
    s = str(text if text is not None else "")
    if ":" not in s:
        return s
    m = (mode or "delete").strip().lower()
    if m == "dash":
        return s.replace(":", "-")
    if m == "space_dash_space":
        return re.sub(r"\s*:\s*", " - ", s)
    if m == "smart":
        s = re.sub(r"\s*:(?:\s+|$)", " - ", s)
        return s.replace(":", "-")
    return s.replace(":", "")


def sanitize_segment(text: Any, colon_mode: str = "smart") -> str:
    s = replace_colons(text, colon_mode)
    s = _BAD_PATH_CHARS.sub("", s)
    return re.sub(r"\s+", " ", s).strip()


def tidy_component(part: str) -> str:
    p = strip_orphan_brackets(part)
    p = _EMPTY_ID_TAG.sub("", p)
    p = re.sub(r"\{\s*(?:[A-Za-z]+-)?\s*\}", "", p)
    p = re.sub(r"\s+-\s+(?=(\s|$))", " ", p)
    p = re.sub(r"\(\s*\)", "", p)
    p = re.sub(r"\[\s*\]", "", p)
    p = re.sub(r"\((\d{4})\)(?:\s*\(\d{4}\))+", r"(\1)", p)
    p = re.sub(r"\s+", " ", p).strip()
    p = p.strip("-").strip()
    return p.rstrip(". ").lstrip(". ")


def _strip_year_suffix(title: str) -> str:
    return re.sub(r"\s*\(\d{4}\)\s*$", "", title).strip()


def build_movie_tokens(
    *,
    title: str,
    year: int | None = None,
    tmdb_id: int | None = None,
    imdb_id: str | None = None,
    quality_label: str = "",
    release_group: str = "",
    edition: str = "",
    custom_formats: list[str] | None = None,
    media_info: dict[str, Any] | None = None,
    colon_mode: str = "smart",
) -> TokenSet:
    mi = media_info or {}
    t_col = replace_colons(title, colon_mode)
    no_year = _strip_year_suffix(t_col)
    values = {
        "Movie Title": t_col,
        "Movie CleanTitle": clean_title(t_col),
        "Movie TitleThe": title_the(t_col),
        "Movie CleanTitleThe": clean_title(title_the(t_col)),
        "Movie TitleWithoutYear": no_year,
        "Movie CleanTitleWithoutYear": clean_title(no_year),
        "Release Year": str(year) if year else "",
        "Year": str(year) if year else "",
        "TmdbId": str(tmdb_id) if tmdb_id else "",
        "ImdbId": str(imdb_id or ""),
        "Quality Title": quality_label,
        "Quality Full": quality_label,
        "Release Group": release_group or "",
        "Edition Tags": edition or "",
        "Custom Formats": " ".join(custom_formats or []),
        "MediaInfo VideoCodec": str(mi.get("video_codec") or ""),
        "MediaInfo AudioCodec": str(mi.get("audio_codec") or ""),
        "MediaInfo AudioChannels": str(mi.get("audio_channels") or ""),
        "MediaInfo VideoDynamicRangeType": str(mi.get("dynamic_range") or ""),
        "MediaInfo VideoDynamicRange": str(mi.get("dynamic_range") or ""),
    }
    return TokenSet(values)


def build_episode_tokens(
    *,
    series_title: str,
    series_year: int | None = None,
    season: int,
    episode: int,
    episode_title: str = "",
    absolute: int | None = None,
    air_date: str = "",
    tmdb_id: int | None = None,
    tvdb_id: int | None = None,
    imdb_id: str | None = None,
    quality_label: str = "",
    release_group: str = "",
    custom_formats: list[str] | None = None,
    media_info: dict[str, Any] | None = None,
    colon_mode: str = "smart",
) -> TokenSet:
    mi = media_info or {}
    s_col = replace_colons(series_title, colon_mode)
    ep_col = replace_colons(episode_title or "", colon_mode)
    no_year = _strip_year_suffix(s_col)
    air_dash = str(air_date or "")[:10]
    air_dot = air_dash.replace("-", ".") if air_dash else ""
    values = {
        "Series Title": s_col,
        "Series CleanTitle": clean_title(s_col),
        "Series TitleThe": title_the(s_col),
        "Series CleanTitleThe": clean_title(title_the(s_col)),
        "Series TitleWithoutYear": no_year,
        "Series CleanTitleWithoutYear": clean_title(no_year),
        "Series Year": str(series_year) if series_year else "",
        "Season": str(season),
        "Episode": str(episode),
        "Absolute": str(absolute) if absolute is not None else "",
        "Episode Title": ep_col,
        "Episode CleanTitle": clean_title(ep_col),
        "Air-Date": air_dash,
        "AirDate": air_dot,
        "TmdbId": str(tmdb_id) if tmdb_id else "",
        "TvdbId": str(tvdb_id) if tvdb_id else "",
        "ImdbId": str(imdb_id or ""),
        "Quality Title": quality_label,
        "Quality Full": quality_label,
        "Release Group": release_group or "",
        "Custom Formats": " ".join(custom_formats or []),
        "MediaInfo VideoCodec": str(mi.get("video_codec") or ""),
        "MediaInfo AudioCodec": str(mi.get("audio_codec") or ""),
        "MediaInfo AudioChannels": str(mi.get("audio_channels") or ""),
        "MediaInfo VideoDynamicRangeType": str(mi.get("dynamic_range") or ""),
        "MediaInfo VideoDynamicRange": str(mi.get("dynamic_range") or ""),
    }
    return TokenSet(values, numeric=("Season", "Episode", "Absolute"))


def render_name(template: str, tokens: TokenSet, colon_mode: str = "smart") -> str:
    raw = render(template, tokens, sanitize=lambda v: sanitize_segment(v, colon_mode)) if has_brace_tokens(template) else str(template or "")
    parts = [tidy_component(p) for p in re.split(r"[\\/]+", raw) if tidy_component(p)]
    return os.path.join(*parts) if parts else ""


def render_movie_path(
    root_path: str,
    ext: str,
    tokens: TokenSet,
    *,
    folder_template: str = "",
    file_template: str = "",
    colon_mode: str = "smart",
) -> Path:
    folder = render_name(folder_template or DEFAULT_MOVIE_FOLDER, tokens, colon_mode)
    filename = render_name(file_template or DEFAULT_MOVIE_FILE, tokens, colon_mode)
    clean_ext = ext if ext.startswith(".") else f".{ext}"
    return Path(root_path) / folder / f"{filename}{clean_ext}"


def render_episode_path(
    root_path: str,
    ext: str,
    tokens: TokenSet,
    *,
    folder_template: str = "",
    season_template: str = "",
    file_template: str = "",
    series_type: str = "standard",
    colon_mode: str = "smart",
) -> Path:
    default_file = DEFAULT_ANIME_FILE if series_type == "anime" else DEFAULT_EPISODE_FILE
    show_dir = render_name(folder_template or DEFAULT_SHOW_FOLDER, tokens, colon_mode)
    season_dir = render_name(season_template or DEFAULT_SEASON_FOLDER, tokens, colon_mode)
    filename = render_name(file_template or default_file, tokens, colon_mode)
    clean_ext = ext if ext.startswith(".") else f".{ext}"
    parts = [p for p in (show_dir, season_dir) if p]
    return Path(root_path).joinpath(*parts) / f"{filename}{clean_ext}"
