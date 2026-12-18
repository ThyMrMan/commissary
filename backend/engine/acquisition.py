"""Wishlist drain, RSS sync, candidate evaluation, and qBittorrent enqueueing."""

from __future__ import annotations

import datetime as dt
import json
import logging
from typing import Any

from backend.clients.prowlarr import ProwlarrClient
from backend.clients.qbittorrent import QBittorrentClient
from backend.clients.tmdb import TMDBClient
from backend.config import SettingsStore
from backend.db import Database
from backend.domain.episode_numbering import resolve_episode_numbers
from backend.domain.quality import evaluate_candidate, meets_cutoff
from backend.domain.release_parse import parse_release
from backend.domain.season_packs import (
    HOLD_NOTE,
    build_season_pack_requests,
    effective_pack_mode,
    season_finished,
    under_active_pack,
)

logger = logging.getLogger("commissary.acquisition")


def _load_json(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        return default


def resolve_library_and_profile(
    db: Database,
    kind: str,
    *,
    tmdb_id: int | None = None,
    target_library_id: int | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any]]:
    """Resolve (library, quality_profile, title_overrides) for a movie or show."""
    entity_kind = "movie" if kind == "movie" else "show"
    with db.read() as conn:
        ovr_row = (
            conn.execute(
                "SELECT * FROM title_overrides WHERE kind = ? AND tmdb_id = ?",
                (entity_kind, int(tmdb_id)),
            ).fetchone()
            if tmdb_id
            else None
        )
        ovr = dict(ovr_row) if ovr_row else {}
        lib_id = target_library_id or ovr.get("library_id")
        lib_row = (
            conn.execute("SELECT * FROM libraries WHERE id = ?", (int(lib_id),)).fetchone()
            if lib_id
            else None
        )
        if not lib_row:
            lib_row = conn.execute(
                "SELECT * FROM libraries WHERE kind = ? ORDER BY is_default DESC, id ASC LIMIT 1",
                (entity_kind,),
            ).fetchone()
        lib = dict(lib_row) if lib_row else None

        prof_id = ovr.get("quality_profile_id") or (lib.get("quality_profile_id") if lib else None)
        prof_row = (
            conn.execute("SELECT * FROM quality_profiles WHERE id = ?", (int(prof_id),)).fetchone()
            if prof_id
            else None
        )
        if not prof_row:
            prof_row = conn.execute(
                "SELECT * FROM quality_profiles WHERE kind = ? ORDER BY is_default DESC, id ASC LIMIT 1",
                (entity_kind,),
            ).fetchone()
        prof = dict(prof_row) if prof_row else None
    return lib, prof, ovr


def is_episode_due(air_date: str | None, *, today: str | None = None) -> bool:
    """True when an episode has already aired (or has no known air date yet)."""
    s = str(air_date or "")[:10]
    if len(s) != 10:
        return True
    today_str = today or dt.date.today().isoformat()
    return s <= today_str


def active_download_keys(db: Database) -> set[tuple[Any, ...]]:
    with db.read() as conn:
        rows = conn.execute(
            "SELECT kind, tmdb_id, release_title, context_json FROM downloads WHERE status IN ('queued', 'downloading', 'settling', 'importing')"
        ).fetchall()
    keys: set[tuple[Any, ...]] = set()
    for r in rows:
        ctx = _load_json(r["context_json"], {})
        tid = str(r["tmdb_id"] or "")
        if r["kind"] == "movie":
            keys.add(("movie", tid))
        elif r["kind"] == "season":
            parsed = parse_release(r["release_title"] or "")
            s_range = ctx.get("season_range")
            if isinstance(s_range, list) and len(s_range) == 2 and s_range[0] is not None and s_range[1] is not None:
                for s_n in range(int(s_range[0]), int(s_range[1]) + 1):
                    keys.add(("season", tid, s_n))
            elif parsed.get("season") is not None and parsed.get("season_end") is not None and parsed["season_end"] >= parsed["season"]:
                for s_n in range(int(parsed["season"]), int(parsed["season_end"]) + 1):
                    keys.add(("season", tid, s_n))
            elif ctx.get("is_series_pack") or parsed.get("is_series_pack") or ctx.get("season_number") is None:
                keys.add(("series", tid))
            else:
                keys.add(("season", tid, int(ctx["season_number"])))
        elif r["kind"] == "episode" and ctx.get("season_number") is not None and ctx.get("episode_number") is not None:
            keys.add(("episode", tid, int(ctx["season_number"]), int(ctx["episode_number"])))
    return keys


def blocklisted_titles(db: Database, kind: str, tmdb_id: int | None) -> set[str]:
    if not tmdb_id:
        return set()
    with db.read() as conn:
        rows = conn.execute(
            "SELECT release_title FROM release_blocklist WHERE kind = ? AND tmdb_id = ?",
            (kind, int(tmdb_id)),
        ).fetchall()
    return {str(r["release_title"]).lower() for r in rows}


async def search_and_rank_for_item(
    db: Database,
    settings: SettingsStore,
    prowlarr: ProwlarrClient,
    tmdb: TMDBClient,
    item: dict[str, Any],
    *,
    current_quality: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Search Prowlarr and return (ranked_candidates, resolved_context)."""
    scope = str(item["kind"])  # movie | episode | season
    tmdb_id = int(item["tmdb_id"])
    lib, prof, ovr = resolve_library_and_profile(
        db, scope, tmdb_id=tmdb_id, target_library_id=item.get("target_library_id")
    )

    title = str(item.get("title") or "")
    year = item.get("year")
    imdb_id = item.get("imdb_id")
    tvdb_id = item.get("tvdb_id")
    aliases: list[str] = list(_load_json(ovr.get("manual_aliases_json"), []))

    # Pull on-demand TMDB details for IDs + aliases (cached in SQLite)
    if tmdb.configured:
        try:
            details = (
                await tmdb.movie_details(tmdb_id)
                if scope == "movie"
                else await tmdb.show_details(tmdb_id)
            )
            title = title or details.get("title") or ""
            year = year or details.get("year")
            imdb_id = imdb_id or details.get("imdb_id")
            tvdb_id = tvdb_id or details.get("tvdb_id")
            for a in details.get("aliases") or []:
                if a and a not in aliases:
                    aliases.append(a)
        except Exception:
            pass

    season = item.get("season_number")
    episode = item.get("episode_number")
    absolute = item.get("absolute_number")
    alt_pair: tuple[int, int] | None = None

    # Resolve per-show episode numbering (TMDB vs TVDB + absolute)
    if scope == "episode" and season is not None and episode is not None:
        with db.read() as conn:
            show_row = conn.execute("SELECT id, numbering_source FROM shows WHERE tmdb_id = ? LIMIT 1", (tmdb_id,)).fetchone()
            if show_row:
                ep_row = conn.execute(
                    "SELECT * FROM episodes WHERE show_id = ? AND season_number = ? AND episode_number = ?",
                    (show_row["id"], int(season), int(episode)),
                ).fetchone()
                if ep_row:
                    num_src = ovr.get("numbering_source") or show_row["numbering_source"] or "tmdb"
                    nums = resolve_episode_numbers(dict(ep_row), numbering_source=num_src)
                    season, episode, absolute = nums.season, nums.episode, nums.absolute
                    if nums.alt_season is not None and nums.alt_episode is not None:
                        alt_pair = (nums.alt_season, nums.alt_episode)

    raw_hits = await prowlarr.search(
        scope,
        title,
        year=year,
        season=season,
        episode=episode,
        absolute=absolute,
        imdb_id=imdb_id,
        tmdb_id=tmdb_id,
        tvdb_id=tvdb_id,
        aliases=aliases,
    )

    blocked = blocklisted_titles(db, scope, tmdb_id)
    want_titles = [t for t in [title, *aliases] if t]
    min_seeders = int(settings.get("qbittorrent.min_seeders", 1) or 0)
    allow_g = _load_json(ovr.get("release_group_allow_json"), [])
    block_g = _load_json(ovr.get("release_group_block_json"), [])

    ranked: list[dict[str, Any]] = []
    for raw in raw_hits:
        ev = evaluate_candidate(
            raw,
            scope,
            prof,
            want_title=want_titles,
            want_year=year,
            want_season=season,
            want_episode=episode,
            want_date=item.get("air_date"),
            want_absolute=absolute,
            want_alt=alt_pair,
            release_group_allow=allow_g,
            release_group_block=block_g,
            min_seeders=min_seeders,
            current_quality=current_quality,
        )
        if ev["title"].lower() in blocked:
            ev["accepted"] = False
            ev["rejection_reasons"].append("Previously blocklisted")
        ranked.append(ev)

    ranked.sort(key=lambda c: (1 if c["accepted"] else 0, c["score"]), reverse=True)
    ctx = {
        "title": title,
        "year": year,
        "tmdb_id": tmdb_id,
        "tvdb_id": tvdb_id,
        "imdb_id": imdb_id,
        "season_number": item.get("season_number"),
        "episode_number": item.get("episode_number"),
        "absolute_number": absolute,
        "air_date": item.get("air_date") or "",
        "want_titles": want_titles,
        "target_library_id": lib["id"] if lib else item.get("target_library_id"),
        "qbit_category": lib.get("qbit_category") if lib else "",
        "wishlist_ids": item.get("wishlist_ids") or ([item["id"]] if item.get("id") else []),
    }
    return ranked, ctx


async def enqueue_candidate(
    db: Database,
    settings: SettingsStore,
    qbit: QBittorrentClient,
    cand: dict[str, Any],
    *,
    scope: str,
    context: dict[str, Any],
    wishlist_id: int | None = None,
    request_id: int | None = None,
) -> dict[str, Any] | None:
    """Send torrent candidate to qBittorrent and persist the download row."""
    ctx = dict(context or {})
    parsed = parse_release(cand.get("title") or "")
    if scope == "season":
        if parsed.get("season") is not None and parsed.get("season_end") is not None and parsed["season_end"] >= parsed["season"]:
            ctx["season_range"] = [int(parsed["season"]), int(parsed["season_end"])]
            ctx["is_series_pack"] = True
        elif parsed.get("is_series_pack") or ctx.get("season_number") is None:
            ctx["is_series_pack"] = True
        elif ctx.get("season_number") is None and parsed.get("season") is not None:
            ctx["season_number"] = int(parsed["season"])

    category = str(ctx.get("qbit_category") or "")
    ratio = float(settings.get("qbittorrent.seed_ratio_goal", 0.0) or 0.0)
    hours = int(settings.get("qbittorrent.seed_time_goal_hours", 0) or 0)
    qhash = await qbit.add_torrent(
        cand["download_url"],
        category=category,
        ratio_limit=ratio,
        seeding_time_minutes=hours * 60 if hours > 0 else 0,
    )
    if not qhash:
        return None

    with db.write() as conn:
        # Collect explicit + matching wanted/held wishlist rows covered by this grab
        wids: set[int] = {int(w) for w in (ctx.get("wishlist_ids") or []) if w is not None}
        if wishlist_id is not None:
            wids.add(int(wishlist_id))
        tid = ctx.get("tmdb_id")
        if tid is not None:
            if scope == "movie":
                for r in conn.execute(
                    "SELECT id FROM wishlist WHERE kind='movie' AND tmdb_id=? AND status IN ('wanted', 'held')",
                    (int(tid),),
                ).fetchall():
                    wids.add(int(r["id"]))
            elif scope == "episode" and ctx.get("season_number") is not None and ctx.get("episode_number") is not None:
                for r in conn.execute(
                    """SELECT id FROM wishlist
                       WHERE kind='episode' AND tmdb_id=? AND season_number=? AND episode_number=?
                         AND status IN ('wanted', 'held')""",
                    (int(tid), int(ctx["season_number"]), int(ctx["episode_number"])),
                ).fetchall():
                    wids.add(int(r["id"]))
            elif scope == "season":
                s_range = ctx.get("season_range")
                if isinstance(s_range, list) and len(s_range) == 2:
                    q_rows = conn.execute(
                        """SELECT id FROM wishlist
                           WHERE kind='episode' AND tmdb_id=? AND season_number BETWEEN ? AND ?
                             AND status IN ('wanted', 'held')""",
                        (int(tid), int(s_range[0]), int(s_range[1])),
                    ).fetchall()
                elif ctx.get("is_series_pack") or ctx.get("season_number") is None:
                    q_rows = conn.execute(
                        """SELECT id FROM wishlist
                           WHERE kind='episode' AND tmdb_id=? AND status IN ('wanted', 'held')""",
                        (int(tid),),
                    ).fetchall()
                else:
                    q_rows = conn.execute(
                        """SELECT id FROM wishlist
                           WHERE kind='episode' AND tmdb_id=? AND season_number=?
                             AND status IN ('wanted', 'held')""",
                        (int(tid), int(ctx["season_number"])),
                    ).fetchall()
                for r in q_rows:
                    wids.add(int(r["id"]))

        sorted_wids = sorted(wids)
        ctx["wishlist_ids"] = sorted_wids

        cur = conn.execute(
            """INSERT INTO downloads
               (kind, tmdb_id, target_library_id, wishlist_id, request_id, release_title,
                indexer_name, info_url, download_url, qbit_hash, qbit_category, status,
                size_bytes, quality_label, context_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'downloading', ?, ?, ?)""",
            (
                scope,
                tid,
                ctx.get("target_library_id"),
                wishlist_id or (sorted_wids[0] if len(sorted_wids) == 1 else None),
                request_id,
                cand["title"],
                cand.get("indexer") or "",
                cand.get("info_url") or "",
                cand["download_url"],
                qhash,
                category,
                int(cand.get("size_bytes") or 0),
                cand.get("quality_label") or "",
                json.dumps(ctx),
            ),
        )
        dl_id = int(cur.lastrowid)
        for wid in sorted_wids:
            conn.execute(
                "UPDATE wishlist SET status='grabbed', note='', last_searched_at=datetime('now'), updated_at=datetime('now') WHERE id=?",
                (wid,),
            )
    src = ctx.get("source") or "auto"
    target_desc = str(ctx.get("title") or f"tmdb:{ctx.get('tmdb_id')}")
    if scope == "episode" and ctx.get("season_number") is not None and ctx.get("episode_number") is not None:
        target_desc += f" S{int(ctx['season_number']):02d}E{int(ctx['episode_number']):02d}"
    elif scope == "season":
        s_range = ctx.get("season_range")
        if isinstance(s_range, list) and len(s_range) == 2:
            target_desc += f" S{int(s_range[0]):02d}-S{int(s_range[1]):02d}"
        elif ctx.get("is_series_pack") or ctx.get("season_number") is None:
            target_desc += " Complete Series"
        else:
            target_desc += f" S{int(ctx['season_number']):02d}"
    logger.info(
        "[%s] Grabbed %s for %r -> %r [%s] via %s (wishlist_ids=%s)",
        src,
        scope,
        target_desc,
        cand["title"],
        cand.get("quality_label") or "?",
        cand.get("indexer") or "?",
        sorted_wids,
    )
    return {"id": dl_id, "qbit_hash": qhash, "release_title": cand["title"]}


def _season_air_dates(db: Database, tmdb_id: int, season_number: int) -> list[str | None]:
    with db.read() as conn:
        w_dates = [
            r["air_date"]
            for r in conn.execute(
                "SELECT air_date FROM wishlist WHERE kind='episode' AND tmdb_id=? AND season_number=?",
                (tmdb_id, season_number),
            ).fetchall()
        ]
        e_dates = [
            r["air_date"]
            for r in conn.execute(
                """SELECT e.air_date FROM episodes e JOIN shows s ON s.id = e.show_id
                   WHERE s.tmdb_id=? AND e.season_number=?""",
                (tmdb_id, season_number),
            ).fetchall()
        ]
    return w_dates + e_dates


async def run_wishlist_drain(
    db: Database,
    settings: SettingsStore,
    prowlarr: ProwlarrClient,
    qbit: QBittorrentClient,
    tmdb: TMDBClient,
) -> dict[str, Any]:
    """Search and grab wanted movies, season packs, and episodes from the wishlist."""
    if not prowlarr.configured or not qbit.configured:
        return {"status": "skipped", "reason": "Prowlarr or qBittorrent not configured"}

    max_grabs = int(settings.get("acquisition.max_grabs_per_run", 10) or 10)
    pack_first = bool(settings.get("acquisition.season_pack_first", True))
    global_pack_pref = str(settings.get("acquisition.season_pack_preference") or "")
    global_min_pack = max(1, int(settings.get("acquisition.min_pack_episodes", 2) or 2))
    quiet_days = int(settings.get("acquisition.season_pack_quiet_days", 14) or 14)
    active = active_download_keys(db)

    with db.read() as conn:
        wanted_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM wishlist WHERE status IN ('wanted', 'held') ORDER BY created_at ASC"
            ).fetchall()
        ]

    movies_todo: list[dict[str, Any]] = []
    eps_todo: list[dict[str, Any]] = []
    for row in wanted_rows:
        tid = str(row["tmdb_id"])
        if row["kind"] == "movie":
            if ("movie", tid) not in active:
                movies_todo.append(row)
        else:
            if not is_episode_due(row.get("air_date")):
                continue
            s, e = row.get("season_number"), row.get("episode_number")
            if ("episode", tid, s, e) not in active and not under_active_pack(int(tid), s, active):
                eps_todo.append(row)

    # Group eligible episodes into season packs per show/profile pack rules
    packable_by_min: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for row in eps_todo:
        _, prof, ovr = resolve_library_and_profile(
            db, "show", tmdb_id=int(row["tmdb_id"]), target_library_id=row.get("target_library_id")
        )
        mode = effective_pack_mode(
            ovr.get("pack_preference"),
            prof.get("season_pack_preference") if prof else None,
            global_pack_first=pack_first,
            global_pref=global_pack_pref,
        )
        if mode in ("prefer_packs", "packs_only", "only"):
            min_m = int((prof or {}).get("min_pack_episodes") or global_min_pack)
            packable_by_min.setdefault((min_m, mode), []).append(row)

    packs: list[dict[str, Any]] = []
    for (min_m, mode), group in packable_by_min.items():
        for p in build_season_pack_requests(group, active, min_episodes=min_m):
            p["_pack_mode"] = mode
            packs.append(p)

    covered_eps: set[tuple[int, int, int]] = set()
    grabbed = 0
    searched = 0
    held = 0

    # 1. Try season packs first
    for pack in packs:
        if grabbed >= max_grabs:
            break
        searched += 1
        ranked, ctx = await search_and_rank_for_item(db, settings, prowlarr, tmdb, pack)
        best = next((c for c in ranked if c["accepted"]), None)
        if best:
            ctx["source"] = "wishlist_drain"
            res = await enqueue_candidate(db, settings, qbit, best, scope="season", context=ctx)
            if res:
                grabbed += 1
                active.add(("season", str(pack["tmdb_id"]), int(pack["season_number"])))
                for s_n, e_n in pack["pack_members"]:
                    covered_eps.add((int(pack["tmdb_id"]), s_n, e_n))
                continue

        # No pack found: check packs_only or Commissary finished-season 'only' hold
        mode = pack.get("_pack_mode")
        should_hold = mode == "packs_only" or (
            mode == "only"
            and season_finished(
                _season_air_dates(db, int(pack["tmdb_id"]), int(pack["season_number"])),
                quiet_days=quiet_days,
            )
        )
        if should_hold:
            held += len(pack["wishlist_ids"])
            for s_n, e_n in pack["pack_members"]:
                covered_eps.add((int(pack["tmdb_id"]), s_n, e_n))
            with db.write() as conn:
                for wid in pack["wishlist_ids"]:
                    conn.execute(
                        "UPDATE wishlist SET status='held', note=?, last_searched_at=datetime('now'), updated_at=datetime('now') WHERE id=?",
                        (HOLD_NOTE, int(wid)),
                    )

    # 2. Movies + uncovered episodes
    singles = movies_todo + [
        ep
        for ep in eps_todo
        if (int(ep["tmdb_id"]), int(ep["season_number"]), int(ep["episode_number"])) not in covered_eps
    ]
    for row in singles:
        if grabbed >= max_grabs:
            break
        lib, prof, _ = resolve_library_and_profile(
            db, row["kind"], tmdb_id=int(row["tmdb_id"]), target_library_id=row.get("target_library_id")
        )
        if lib and not lib.get("auto_search", 1):
            continue
        # Skip if already owned at or above cutoff
        current_q = _owned_quality(db, row)
        if current_q:
            if not (lib and lib.get("allow_upgrades", 1)) or not (prof and prof.get("upgrade_allowed", 1)):
                continue
            if meets_cutoff(current_q, prof.get("cutoff_quality") if prof else None):
                continue

        searched += 1
        ranked, ctx = await search_and_rank_for_item(
            db, settings, prowlarr, tmdb, row, current_quality=current_q
        )
        best = next((c for c in ranked if c["accepted"]), None)
        if best:
            ctx["source"] = "wishlist_drain"
            res = await enqueue_candidate(
                db,
                settings,
                qbit,
                best,
                scope=row["kind"],
                context=ctx,
                wishlist_id=row["id"],
                request_id=row.get("request_id"),
            )
            if res:
                grabbed += 1
        else:
            with db.write() as conn:
                conn.execute(
                    "UPDATE wishlist SET last_searched_at=datetime('now') WHERE id=?",
                    (row["id"],),
                )

    return {"status": "completed", "searched": searched, "grabbed": grabbed, "held": held}


def _owned_quality(db: Database, wish_row: dict[str, Any]) -> str | None:
    with db.read() as conn:
        if wish_row["kind"] == "movie":
            r = conn.execute(
                "SELECT quality_label FROM movies WHERE tmdb_id=? AND has_file=1 LIMIT 1",
                (int(wish_row["tmdb_id"]),),
            ).fetchone()
            return r["quality_label"] if r else None
        r = conn.execute(
            """SELECT e.quality_label FROM episodes e JOIN shows s ON s.id = e.show_id
               WHERE s.tmdb_id=? AND e.season_number=? AND e.episode_number=? AND e.has_file=1 LIMIT 1""",
            (int(wish_row["tmdb_id"]), int(wish_row["season_number"]), int(wish_row["episode_number"])),
        ).fetchone()
        return r["quality_label"] if r else None


async def run_rss_sync(
    db: Database,
    settings: SettingsStore,
    prowlarr: ProwlarrClient,
    qbit: QBittorrentClient,
) -> dict[str, Any]:
    """Match Prowlarr's latest RSS feed against wanted wishlist items (packs first, then singles)."""
    if not prowlarr.configured or not qbit.configured:
        return {"status": "skipped", "reason": "Prowlarr or qBittorrent not configured"}

    feed = await prowlarr.fetch_rss(limit=150)
    if not feed:
        return {"status": "completed", "feed_items": 0, "grabbed": 0}

    active = active_download_keys(db)
    pack_first = bool(settings.get("acquisition.season_pack_first", True))
    global_pack_pref = str(settings.get("acquisition.season_pack_preference") or "")
    global_min_pack = max(1, int(settings.get("acquisition.min_pack_episodes", 2) or 2))
    quiet_days = int(settings.get("acquisition.season_pack_quiet_days", 14) or 14)
    min_seeders = int(settings.get("qbittorrent.min_seeders", 1) or 0)

    with db.read() as conn:
        wanted = [
            dict(r)
            for r in conn.execute("SELECT * FROM wishlist WHERE status IN ('wanted', 'held')").fetchall()
        ]

    eps = [w for w in wanted if w["kind"] == "episode" and is_episode_due(w.get("air_date"))]
    movies = [w for w in wanted if w["kind"] == "movie"]

    packable_by_min: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for row in eps:
        _, prof, ovr = resolve_library_and_profile(
            db, "show", tmdb_id=int(row["tmdb_id"]), target_library_id=row.get("target_library_id")
        )
        mode = effective_pack_mode(
            ovr.get("pack_preference"),
            prof.get("season_pack_preference") if prof else None,
            pack_first,
            global_pref=global_pack_pref,
        )
        if mode in ("prefer_packs", "packs_only", "only"):
            min_m = int((prof or {}).get("min_pack_episodes") or global_min_pack)
            packable_by_min.setdefault((min_m, mode), []).append(row)

    packs: list[dict[str, Any]] = []
    for (min_m, mode), group in packable_by_min.items():
        for p in build_season_pack_requests(group, active, min_episodes=min_m):
            p["_pack_mode"] = mode
            packs.append(p)

    grabbed = 0
    grab_log: list[dict[str, Any]] = []
    covered: set[tuple[int, int, int]] = set()

    # Match season packs from RSS first
    for pack in packs:
        lib, prof, ovr = resolve_library_and_profile(
            db, "show", tmdb_id=int(pack["tmdb_id"]), target_library_id=pack.get("target_library_id")
        )
        if lib and not lib.get("auto_search", 1):
            continue
        mode = pack.get("_pack_mode") or effective_pack_mode(
            ovr.get("pack_preference"),
            prof.get("season_pack_preference") if prof else None,
            pack_first,
            global_pref=global_pack_pref,
        )
        if mode in ("episodes_only", "prefer_episodes"):
            continue
        aliases = _load_json(ovr.get("manual_aliases_json"), [])
        blocked = blocklisted_titles(db, "season", int(pack["tmdb_id"]))
        matches = [
            ev
            for raw in feed
            if raw["title"].lower() not in blocked
            and (
                ev := evaluate_candidate(
                    raw,
                    "season",
                    prof,
                    want_title=[pack["title"], *aliases],
                    want_season=pack["season_number"],
                    release_group_allow=_load_json(ovr.get("release_group_allow_json"), []),
                    release_group_block=_load_json(ovr.get("release_group_block_json"), []),
                    min_seeders=min_seeders,
                )
            )["accepted"]
        ]
        if matches:
            matches.sort(key=lambda c: c["score"], reverse=True)
            ctx = {
                "source": "rss_sync",
                "title": pack["title"],
                "year": pack.get("year"),
                "tmdb_id": pack["tmdb_id"],
                "season_number": pack["season_number"],
                "want_titles": [pack["title"], *aliases],
                "target_library_id": lib["id"] if lib else pack.get("target_library_id"),
                "qbit_category": lib.get("qbit_category") if lib else "",
                "wishlist_ids": pack["wishlist_ids"],
            }
            if await enqueue_candidate(db, settings, qbit, matches[0], scope="season", context=ctx):
                grabbed += 1
                grab_log.append(
                    {
                        "scope": "season",
                        "matched": f"{pack['title']} S{int(pack['season_number']):02d}",
                        "release": matches[0]["title"],
                    }
                )
                active.add(("season", str(pack["tmdb_id"]), int(pack["season_number"])))
                for s_n, e_n in pack["pack_members"]:
                    covered.add((int(pack["tmdb_id"]), s_n, e_n))
        elif mode == "packs_only" or (
            mode == "only"
            and season_finished(_season_air_dates(db, int(pack["tmdb_id"]), int(pack["season_number"])), quiet_days=quiet_days)
        ):
            for s_n, e_n in pack["pack_members"]:
                covered.add((int(pack["tmdb_id"]), s_n, e_n))

    # Match single movies & uncovered episodes from RSS
    for row in movies + eps:
        tid = int(row["tmdb_id"])
        if row["kind"] == "movie":
            if ("movie", str(tid)) in active:
                continue
        else:
            s, e = int(row["season_number"]), int(row["episode_number"])
            if ("episode", str(tid), s, e) in active or under_active_pack(tid, s, active) or (tid, s, e) in covered:
                continue

        lib, prof, ovr = resolve_library_and_profile(
            db, row["kind"], tmdb_id=tid, target_library_id=row.get("target_library_id")
        )
        if lib and not lib.get("auto_search", 1):
            continue
        current_q = _owned_quality(db, row)
        if current_q:
            if not (lib and lib.get("allow_upgrades", 1)) or not (prof and prof.get("upgrade_allowed", 1)):
                continue
            if meets_cutoff(current_q, prof.get("cutoff_quality") if prof else None):
                continue

        aliases = _load_json(ovr.get("manual_aliases_json"), [])
        blocked = blocklisted_titles(db, row["kind"], tid)
        matches = [
            ev
            for raw in feed
            if raw["title"].lower() not in blocked
            and (
                ev := evaluate_candidate(
                    raw,
                    row["kind"],
                    prof,
                    want_title=[row["title"], *aliases],
                    want_year=row.get("year"),
                    want_season=row.get("season_number"),
                    want_episode=row.get("episode_number"),
                    want_date=row.get("air_date"),
                    release_group_allow=_load_json(ovr.get("release_group_allow_json"), []),
                    release_group_block=_load_json(ovr.get("release_group_block_json"), []),
                    min_seeders=min_seeders,
                    current_quality=current_q,
                )
            )["accepted"]
        ]
        if matches:
            matches.sort(key=lambda c: c["score"], reverse=True)
            ctx = {
                "source": "rss_sync",
                "title": row["title"],
                "year": row.get("year"),
                "tmdb_id": tid,
                "season_number": row.get("season_number"),
                "episode_number": row.get("episode_number"),
                "air_date": row.get("air_date") or "",
                "want_titles": [row["title"], *aliases],
                "target_library_id": lib["id"] if lib else row.get("target_library_id"),
                "qbit_category": lib.get("qbit_category") if lib else "",
                "wishlist_ids": [row["id"]],
            }
            if await enqueue_candidate(
                db, settings, qbit, matches[0], scope=row["kind"], context=ctx, wishlist_id=row["id"], request_id=row.get("request_id")
            ):
                grabbed += 1
                matched_lbl = (
                    f"{row['title']} S{int(row['season_number']):02d}E{int(row['episode_number']):02d}"
                    if row["kind"] == "episode"
                    else str(row["title"])
                )
                grab_log.append(
                    {"scope": row["kind"], "matched": matched_lbl, "release": matches[0]["title"]}
                )
                if row["kind"] == "movie":
                    active.add(("movie", str(tid)))
                else:
                    active.add(("episode", str(tid), int(row["season_number"]), int(row["episode_number"])))

    return {"status": "completed", "feed_items": len(feed), "grabbed": grabbed, "grabs": grab_log}
