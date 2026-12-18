"""Unit tests for Commissary v2 pure domain modules, DB, crypto, and auth."""

from __future__ import annotations

import os
from pathlib import Path

from backend.auth import authenticate_local, create_local_user, upsert_plex_user
from backend.config import SettingsStore
from backend.crypto import CryptoBox
from backend.db import Database
from backend.domain.episode_numbering import map_absolute_to_season_episode, resolve_episode_numbers
from backend.domain.importer import execute_import, plan_import
from backend.domain.mediainfo import parse_ffprobe
from backend.domain.naming import (
    build_episode_tokens,
    build_movie_tokens,
    render_episode_path,
    render_movie_path,
)
from backend.domain.naming_tokens import TokenSet, render, strip_orphan_brackets
from backend.domain.packed_release import PACKED, UNKNOWN, VIDEO, classify, refusal_reason
from backend.domain.quality import evaluate_candidate, meets_cutoff
from backend.domain.release_parse import (
    arc_episode_match,
    fansub_absolute_episode,
    parse_release,
    titles_match,
)
from backend.domain.season_packs import (
    build_season_pack_requests,
    effective_pack_mode,
    season_finished,
    under_active_pack,
)
from backend.domain.settle import SettleTracker


def test_naming_tokens_trash_guide_and_orphan_brackets():
    tokens = build_episode_tokens(
        series_title="Marvel's Daredevil",
        series_year=2015,
        season=1,
        episode=3,
        absolute=3,
        episode_title="Rabbit in a Snowstorm",
        tmdb_id=61889,
        quality_label="WEBDL-1080p",
        release_group="NTb",
        custom_formats=["DV"],
        media_info={"audio_codec": "EAC3", "audio_channels": "5.1", "video_codec": "x265"},
    )
    tpl = (
        "{Series CleanTitleWithoutYear} {(Series Year)} - S{season:00}E{episode:00} - "
        "{Episode CleanTitle:15} {[Custom Formats]}{[Quality Full]}"
        "{[Mediainfo AudioCodec}{ Mediainfo AudioChannels]}{[Mediainfo VideoCodec]}{-Release Group}"
    )
    rendered = render(tpl, tokens)
    assert rendered == "Marvels Daredevil (2015) - S01E03 - Rabbit in a Sno [DV][WEBDL-1080p][EAC3 5.1][x265]-NTb"

    # Missing second half of split bracket cleans up cleanly
    sparse = TokenSet({"AudioCodec": "EAC3", "AudioChannels": ""})
    assert strip_orphan_brackets(render("{[AudioCodec}{ AudioChannels]}", sparse)) == "EAC3"


def test_movie_and_anime_paths():
    mt = build_movie_tokens(title="Dune: Part Two", year=2024, tmdb_id=693134, quality_label="Remux-2160p")
    mp = render_movie_path("/media/movies", ".mkv", mt, colon_mode="smart")
    assert "Dune - Part Two (2024)" in str(mp)
    assert "tmdb-693134" in str(mp)
    assert mp.name.endswith("[Remux-2160p].mkv")

    et = build_episode_tokens(
        series_title="One Piece",
        series_year=1999,
        season=20,
        episode=179,
        absolute=1071,
        episode_title="Luffy's Peak",
        tvdb_id=81797,
        quality_label="WEBDL-1080p",
    )
    ep = render_episode_path("/media/anime", ".mkv", et, series_type="anime")
    assert "Season 20" in str(ep)
    assert "S20E179 - 1071" in ep.name


def test_fansub_arc_and_subtitle_release_matching():
    p = parse_release("[SubsPlease] One Piece - 1071 (1080p) [ABC12345].mkv")
    assert p["release_group"] == "SubsPlease"
    assert p["resolution"] == "1080p"
    assert p["absolute"] == 1071
    assert fansub_absolute_episode("[SubsPlease] One Piece - 1071 (1080p)") == 1071
    assert titles_match("[SubsPlease] One Piece - 1071 (1080p)", "One Piece")

    assert arc_episode_match("[SubsPlease] Bleach - Sennen Kessen Hen - 48 [1080p]", "Bleach", 48)
    assert not arc_episode_match("[SubsPlease] Bleach - Sennen Kessen Hen - 48 [1080p]", "Bleach", 47)

    assert titles_match("Attack on Titan/Extras/Wrong Show - S01E01.mkv", "Extras") is False
    assert titles_match("The.Super.2018.1080p.WEB-DL-FGT", "The Super Mario Galaxy Movie") is False
    # Non-Latin / empty-normalized titles must never wildcard-match unrelated shows
    cjk_rel = "ぱにぽにだっしゅ！ S01 [Blu-ray][ISO (A)][16:9][AVC][720x480][AC3 2.0][Dual Audio][Softsubs]"
    assert titles_match(cjk_rel, "The Wire") is False
    assert titles_match("S01E01.1080p.WEB-DL.mkv", "The Wire") is False
    assert parse_release(cjk_rel)["resolution"] == "480p"


def test_quality_evaluation_and_cutoff():
    profile = {
        "allowed_qualities": ["WEBDL-1080p", "Bluray-1080p", "Remux-1080p"],
        "cutoff_quality": "Bluray-1080p",
        "custom_formats": [{"name": "HDR", "pattern": r"\bHDR10\b", "score": 50}],
        "reject_terms": ["CAM", "HC"],
    }
    good = evaluate_candidate(
        {"title": "Dune.Part.Two.2024.1080p.BluRay.HDR10.x265-NTb", "seeders": 30, "size_bytes": 10_000_000_000},
        "movie",
        profile,
        want_title="Dune: Part Two",
        want_year=2024,
        release_group_allow=["NTb"],
    )
    assert good["accepted"] is True
    assert good["quality_label"] == "Bluray-1080p"
    assert good["custom_formats"] == ["HDR"]
    assert meets_cutoff("Bluray-1080p", "Bluray-1080p") is True
    assert meets_cutoff("WEBDL-1080p", "Bluray-1080p") is False

    blocked = evaluate_candidate(
        {"title": "Dune.Part.Two.2024.1080p.BluRay.x265-BADGRP", "seeders": 30, "size_bytes": 10_000_000_000},
        "movie",
        profile,
        want_title="Dune: Part Two",
        want_year=2024,
        release_group_block=["BADGRP"],
    )
    assert blocked["accepted"] is False
    assert any("blocked" in r.lower() for r in blocked["rejection_reasons"])

    # All-seasons / complete-series search (want_season=None) accepts both complete series & season packs, preferring complete series
    s_pack = evaluate_candidate(
        {"title": "Breaking.Bad.S02.1080p.BluRay.x264-DEMAND", "seeders": 40, "size_bytes": 25_000_000_000},
        "season",
        profile,
        want_title="Breaking Bad",
        want_season=None,
    )
    complete = evaluate_candidate(
        {"title": "Breaking.Bad.S01-S05.Complete.1080p.BluRay.x264-DEMAND", "seeders": 40, "size_bytes": 120_000_000_000},
        "season",
        profile,
        want_title="Breaking Bad",
        want_season=None,
    )
    assert s_pack["accepted"] is True and complete["accepted"] is True
    assert complete["score"] > s_pack["score"]

    # Raw disc ISO release is rejected even if title/season matches
    iso_rel = evaluate_candidate(
        {"title": "The.Wire.S01.[Blu-ray][ISO (A)][1920x1080]", "seeders": 20, "size_bytes": 40_000_000_000},
        "season",
        profile,
        want_title="The Wire",
        want_season=1,
    )
    assert iso_rel["accepted"] is False
    assert any("iso" in r.lower() for r in iso_rel["rejection_reasons"])


def test_packed_release_and_settle_tracker(tmp_path: Path):
    assert classify(["movie.part01.rar", "movie.part02.rar"]) == PACKED
    assert classify(["disc1.iso"]) == PACKED
    assert classify(["movie.mkv", "subs.rar"]) == VIDEO
    assert classify(["movie-sample.mkv", "movie.r00"]) == PACKED
    assert classify([]) == UNKNOWN
    assert "rar" in refusal_reason(["movie.part01.rar", "movie.r00"], before_finishing=True).lower()

    f = tmp_path / "ep.mkv"
    f.write_bytes(b"12345678")
    tracker = SettleTracker(required_reads=2)
    assert tracker.has_settled("dl-1", str(f)) is False
    assert tracker.has_settled("dl-1", str(f)) is True
    # Changing file resets settle
    assert tracker.has_settled("dl-2", str(f)) is False
    f.write_bytes(b"1234567890123456")
    os.utime(f, (f.stat().st_atime + 10, f.stat().st_mtime + 10))
    assert tracker.has_settled("dl-2", str(f)) is False
    assert tracker.has_settled("dl-2", str(f)) is True


def test_season_packs_and_episode_numbering():
    assert effective_pack_mode("only", "episodes_only", global_pack_first=False) == "only"
    assert effective_pack_mode("auto", "packs_only", global_pack_first=False) == "packs_only"
    assert effective_pack_mode("auto", "auto", global_pack_first=True) == "prefer_packs"
    assert effective_pack_mode("auto", "auto", global_pref="packs_only") == "packs_only"
    assert effective_pack_mode("auto", "auto", global_pref="episodes_only") == "episodes_only"
    assert effective_pack_mode("auto", "prefer_packs", global_pref="episodes_only") == "prefer_packs"
    assert effective_pack_mode("prefer_episodes", "packs_only", global_pref="packs_only") == "prefer_episodes"
    assert season_finished(["2025-01-01", "2025-01-08"], today="2026-01-01") is True
    assert season_finished(["2025-01-01", None], today="2026-01-01") is False
    assert under_active_pack(9, 2, {("season", "9", 2)}) is True

    rows = [
        {"id": 1, "tmdb_id": 9, "target_library_id": 2, "title": "Silo", "year": 2023, "season_number": 2, "episode_number": 1},
        {"id": 2, "tmdb_id": 9, "target_library_id": 2, "title": "Silo", "year": 2023, "season_number": 2, "episode_number": 2},
    ]
    packs = build_season_pack_requests(rows, set(), min_episodes=2)
    assert len(packs) == 1 and packs[0]["season_number"] == 2 and len(packs[0]["pack_members"]) == 2

    ep_row = {"season_number": 1, "episode_number": 25, "tvdb_season": 2, "tvdb_episode": 1, "absolute_number": 25}
    nums = resolve_episode_numbers(ep_row, numbering_source="tvdb")
    assert (nums.season, nums.episode, nums.alt_season, nums.alt_episode, nums.absolute) == (2, 1, 1, 25, 25)
    assert map_absolute_to_season_episode([ep_row], 25) == (1, 25)


def test_mediainfo_parser_and_atomic_import(tmp_path: Path):
    mi = parse_ffprobe(
        {
            "format": {"duration": "3600.0"},
            "streams": [
                {"codec_type": "video", "codec_name": "hevc", "width": 3840, "height": 2160, "color_transfer": "smpte2084"},
                {"codec_type": "audio", "codec_name": "eac3", "profile": "Dolby Digital Plus + Dolby Atmos", "channels": 6, "tags": {"language": "eng"}},
            ],
        }
    )
    assert mi["resolution"] == "2160p"
    assert mi["video_codec"] == "x265"
    assert mi["dynamic_range"] == "HDR10"
    assert mi["audio_codec"] == "EAC3 Atmos"

    dl_dir = tmp_path / "downloads"
    lib_dir = tmp_path / "movies"
    dl_dir.mkdir()
    src = dl_dir / "Silo.2023.S01E01.1080p.WEB-DL-NTb.mkv"
    src.write_bytes(b"fake video bytes" * 100)
    plan = plan_import(
        scope="episode",
        src_file=src,
        library={"root_path": str(lib_dir), "series_type": "standard", "colon_replacement": "smart"},
        title="Silo",
        year=2023,
        tmdb_id=125988,
        season=1,
        episode=1,
        episode_title="Freedom Day",
        probe={"resolution": "1080p", "duration_sec": 3000.0},
        expected_duration_sec=3000.0,
    )
    assert plan["action"] == "import"
    res = execute_import(plan, mode="hardlink")
    assert res["ok"] is True
    assert Path(res["dest_path"]).is_file()
    assert src.is_file(), "hardlink preserves seeding copy"


def test_db_settings_crypto_and_auth(tmp_path: Path):
    db = Database(tmp_path / "commissary.db")
    crypto = CryptoBox(tmp_path / ".encryption_key")
    settings = SettingsStore(db, crypto)

    settings.set("tmdb.api_key", "super-secret-tmdb")
    assert settings.get("tmdb.api_key") == "super-secret-tmdb"
    assert settings.get_all(mask_secrets=True)["tmdb.api_key"] == "__SET__"
    assert settings.get("plex.client_id").startswith("commissary-v2-")

    admin = create_local_user(db, "admin", "password123", role="admin", auto_approve=True)
    assert authenticate_local(db, "admin", "password123").id == admin.id
    assert authenticate_local(db, "admin", "wrongpass") is None

    plex_u = upsert_plex_user(
        db,
        plex_account_id="999",
        plex_username="friend",
        plex_thumb=None,
        is_server_owner=False,
        allow_signup=True,
        default_auto_approve=False,
    )
    assert plex_u is not None and plex_u.role == "member" and plex_u.auto_approve is False
