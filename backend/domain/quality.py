"""Quality ranking, profile evaluation, custom formats, and scope validation."""

from __future__ import annotations

import json
import re
from typing import Any

from backend.domain.release_parse import (
    arc_episode_match,
    arc_episode_number,
    compared_title,
    extract_title,
    has_absolute_episode,
    parse_release,
    titles_match,
    wanted_text,
)

# Ascending quality ladder (higher = better)
QUALITY_LADDER: list[str] = [
    "CAM",
    "DVD",
    "HDTV-480p",
    "WEBRip-480p",
    "WEBDL-480p",
    "Bluray-480p",
    "HDTV-720p",
    "WEBRip-720p",
    "WEBDL-720p",
    "Bluray-720p",
    "HDTV-1080p",
    "WEBRip-1080p",
    "WEBDL-1080p",
    "Bluray-1080p",
    "Remux-1080p",
    "HDTV-2160p",
    "WEBRip-2160p",
    "WEBDL-2160p",
    "Bluray-2160p",
    "Remux-2160p",
]
QUALITY_RANK: dict[str, int] = {q: i + 1 for i, q in enumerate(QUALITY_LADDER)}


def quality_label(parsed: dict[str, Any], probe_resolution: str | None = None) -> str:
    """Resolve canonical quality label like 'WEBDL-1080p' or 'Remux-2160p'."""
    src = parsed.get("source") or "WEBDL"
    if src in ("CAM", "DVD"):
        return src
    res = probe_resolution or parsed.get("resolution") or "1080p"
    if res not in ("480p", "720p", "1080p", "2160p"):
        res = "1080p"
    candidate = f"{src}-{res}"
    return candidate if candidate in QUALITY_RANK else f"WEBDL-{res}"


def rank_of(label: str | None) -> int:
    if not label:
        return 0
    if label in QUALITY_RANK:
        return QUALITY_RANK[label]
    # Fallback by bare resolution
    low = label.lower()
    if "2160" in low or "4k" in low:
        return QUALITY_RANK["WEBDL-2160p"]
    if "1080" in low:
        return QUALITY_RANK["WEBDL-1080p"]
    if "720" in low:
        return QUALITY_RANK["WEBDL-720p"]
    if "480" in low:
        return QUALITY_RANK["WEBDL-480p"]
    return 0


def meets_cutoff(current_label: str | None, cutoff_label: str | None) -> bool:
    if not cutoff_label:
        return False
    return rank_of(current_label) >= rank_of(cutoff_label) > 0


def _parse_json_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            v = json.loads(raw)
            return v if isinstance(v, list) else []
        except ValueError:
            return []
    return []


def score_custom_formats(release_title: str, custom_formats: list[dict[str, Any]]) -> tuple[int, list[str]]:
    """Score custom format rules: [{"name": "DV", "pattern": "\\bDV\\b", "score": 50}]."""
    total = 0
    matched: list[str] = []
    for cf in custom_formats or []:
        if not isinstance(cf, dict):
            continue
        pat = str(cf.get("pattern") or "").strip()
        name = str(cf.get("name") or "").strip()
        if not pat or not name:
            continue
        try:
            if re.search(pat, release_title, re.I):
                total += int(cf.get("score") or 0)
                matched.append(name)
        except re.error:
            continue
    return total, matched


_DISC_IMAGE_RE = re.compile(
    r"(?:\[[^\]]*\bISO\b[^\]]*\]|\b(?:BDISO|DVDISO|BDMV|VIDEO_TS)\b|\.iso(?![A-Za-z0-9]))", re.I
)


def validate_scope(
    parsed: dict[str, Any],
    scope: str,
    *,
    want_title: Any = None,
    want_year: int | None = None,
    want_season: int | None = None,
    want_episode: int | None = None,
    want_date: str | None = None,
    want_absolute: int | None = None,
    want_alt: tuple[int, int] | None = None,
) -> str | None:
    """Return None when release matches wanted scope/title, else rejection reason."""
    raw_title = parsed.get("title") or ""
    if want_title:
        is_arc = scope == "episode" and arc_episode_match(raw_title, want_title, want_episode)
        if not is_arc and not titles_match(raw_title, want_title, want_year):
            if scope == "episode" and arc_episode_number(raw_title, want_title) is not None:
                return "Wrong episode"
            got = compared_title(raw_title) or extract_title(raw_title) or "?"
            return f"Wrong title ({got} — wanted {wanted_text(want_title)})"

    season, episode = parsed.get("season"), parsed.get("episode")
    if scope == "movie":
        if season is not None or parsed.get("is_season_pack") or parsed.get("is_series_pack"):
            return "This is a TV release, not the movie"
        py = parsed.get("year")
        if want_year and py and (py < want_year or py > want_year + 1):
            return f"Wrong year ({py} — wanted {want_year})"
        return None

    if scope == "episode":
        if episode is None:
            if want_date and parsed.get("air_date") == want_date:
                return None
            if want_absolute and has_absolute_episode(raw_title, want_absolute):
                return None
            if not parsed.get("is_season_pack") and arc_episode_match(raw_title, want_title, want_episode):
                return None
            return "Not a single episode"
        if want_season is not None and want_episode is not None:
            end_ep = parsed.get("episode_end") or episode
            if season == want_season and episode <= want_episode <= end_ep:
                return None
            if want_alt and season == want_alt[0] and episode <= want_alt[1] <= end_ep:
                return None
            return f"Wrong episode (S{season:02d}E{episode:02d})"
        return None

    if scope == "season":
        if episode is not None:
            return "Single episode, wanted a season pack"
        if not parsed.get("is_season_pack") and not parsed.get("is_series_pack"):
            return "Not a season pack"
        if want_season is not None and season is not None and season != want_season:
            if not parsed.get("is_series_pack"):
                return f"Wrong season (S{season:02d} — wanted S{want_season:02d})"
        return None

    return None


def evaluate_candidate(
    cand: dict[str, Any],
    scope: str,
    profile: dict[str, Any] | None = None,
    *,
    want_title: Any = None,
    want_year: int | None = None,
    want_season: int | None = None,
    want_episode: int | None = None,
    want_date: str | None = None,
    want_absolute: int | None = None,
    want_alt: tuple[int, int] | None = None,
    release_group_allow: list[str] | None = None,
    release_group_block: list[str] | None = None,
    min_seeders: int = 1,
    current_quality: str | None = None,
) -> dict[str, Any]:
    """Evaluate and score a Prowlarr candidate against scope, profile, and overrides."""
    title = str(cand.get("title") or "")
    parsed = parse_release(title)
    q_label = quality_label(parsed)
    q_rank = rank_of(q_label)
    reasons: list[str] = []

    scope_err = validate_scope(
        parsed,
        scope,
        want_title=want_title,
        want_year=want_year,
        want_season=want_season,
        want_episode=want_episode,
        want_date=want_date,
        want_absolute=want_absolute,
        want_alt=want_alt,
    )
    if scope_err:
        reasons.append(scope_err)

    if _DISC_IMAGE_RE.search(title):
        reasons.append("Raw disc image (ISO/BDMV) not supported")

    seeders = int(cand.get("seeders") or 0)
    if min_seeders > 0 and seeders < min_seeders:
        reasons.append(f"Too few seeders ({seeders} < {min_seeders})")

    profile = profile or {}
    allowed = _parse_json_list(profile.get("allowed_qualities_json") or profile.get("allowed_qualities"))
    if allowed and q_label not in allowed:
        reasons.append(f"Quality {q_label} not in profile")

    if current_quality and q_rank <= rank_of(current_quality):
        reasons.append(f"Not an upgrade over {current_quality}")

    group = (parsed.get("release_group") or "").lower()
    allow_g = [g.lower() for g in (release_group_allow or []) if g]
    block_g = [g.lower() for g in (release_group_block or []) if g]
    if allow_g and group not in allow_g:
        reasons.append(f"Release group '{parsed.get('release_group') or '?'}' not in allow list")
    if block_g and group in block_g:
        reasons.append(f"Release group '{parsed.get('release_group')}' is blocked")

    reject_terms = _parse_json_list(profile.get("reject_terms_json") or profile.get("reject_terms"))
    for term in reject_terms:
        if term and re.search(re.escape(str(term)), title, re.I):
            reasons.append(f"Contains rejected term '{term}'")
            break

    require_terms = _parse_json_list(profile.get("require_terms_json") or profile.get("require_terms"))
    for term in require_terms:
        if term and not re.search(re.escape(str(term)), title, re.I):
            reasons.append(f"Missing required term '{term}'")
            break

    size_bytes = int(cand.get("size_bytes") or 0)
    size_mb = size_bytes / (1024 * 1024) if size_bytes > 0 else 0.0
    min_mb = int(profile.get("min_size_mb") or 0)
    max_mb = int(profile.get("max_size_mb") or 0)
    if scope != "season":
        if min_mb > 0 and 0 < size_mb < min_mb:
            reasons.append(f"Too small ({size_mb:.0f} MB < {min_mb} MB)")
        if max_mb > 0 and size_mb > max_mb:
            reasons.append(f"Too large ({size_mb:.0f} MB > {max_mb} MB)")

    cfs = _parse_json_list(profile.get("custom_formats_json") or profile.get("custom_formats"))
    cf_score, cf_names = score_custom_formats(title, cfs)

    # Composite score: quality rank * 100 + custom formats + proper bonus + bounded seeder tie-break
    series_bonus = 250 if (scope == "season" and want_season is None and parsed.get("is_series_pack")) else 0
    score = q_rank * 100 + cf_score + series_bonus + (15 if parsed.get("proper") else 0) + min(seeders, 50)
    return {
        **cand,
        "parsed": parsed,
        "quality_label": q_label,
        "quality_rank": q_rank,
        "custom_formats": cf_names,
        "custom_format_score": cf_score,
        "score": score,
        "accepted": len(reasons) == 0,
        "rejection_reasons": reasons,
    }
