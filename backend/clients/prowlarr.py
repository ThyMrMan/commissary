"""Async Prowlarr client: multi-strategy torrent search and RSS feed polling."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from backend.config import SettingsStore

MOVIE_CATS = [2000]
TV_CATS = [5000, 5070]


def _imdb_num(imdb_id: str | None) -> str | None:
    if not imdb_id:
        return None
    s = str(imdb_id).strip().lower()
    if s.startswith("tt"):
        s = s[2:]
    return s if s.isdigit() else None


def build_search_queries(
    scope: str,
    title: str,
    *,
    year: int | None = None,
    season: int | None = None,
    episode: int | None = None,
    absolute: int | None = None,
    imdb_id: str | None = None,
    tmdb_id: int | None = None,
    tvdb_id: int | None = None,
    aliases: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Build ordered Prowlarr search parameter dicts (ID-based first, then text/anime)."""
    strategies: list[dict[str, Any]] = []
    imdb_n = _imdb_num(imdb_id)
    clean_title = title.strip()

    if scope == "movie":
        id_parts = []
        if imdb_n:
            id_parts.append(f"{{ImdbId:tt{imdb_n}}}")
        if tmdb_id:
            id_parts.append(f"{{TmdbId:{int(tmdb_id)}}}")
        if id_parts:
            strategies.append({"query": " ".join(id_parts), "type": "movie", "categories": MOVIE_CATS})
        q = f"{clean_title} {year}" if year else clean_title
        strategies.append({"query": q, "type": "search", "categories": MOVIE_CATS})
        for alias in (aliases or [])[:2]:
            aq = f"{alias.strip()} {year}" if year else alias.strip()
            if aq.lower() != q.lower():
                strategies.append({"query": aq, "type": "search", "categories": MOVIE_CATS})
        return strategies

    # TV / Anime episode or season pack
    if scope == "episode" and season is not None and episode is not None:
        tag = f"S{int(season):02d}E{int(episode):02d}"
        if tvdb_id:
            strategies.append(
                {"query": f"{{TvdbId:{int(tvdb_id)}}} {{Season:{int(season)}}} {{Episode:{int(episode)}}}", "type": "tvsearch", "categories": TV_CATS}
            )
        elif imdb_n:
            strategies.append(
                {"query": f"{{ImdbId:tt{imdb_n}}} {{Season:{int(season)}}} {{Episode:{int(episode)}}}", "type": "tvsearch", "categories": TV_CATS}
            )
        strategies.append({"query": f"{clean_title} {tag}", "type": "search", "categories": TV_CATS})
        if absolute is not None and int(absolute) > 0:
            strategies.append({"query": f"{clean_title} {int(absolute):02d}", "type": "search", "categories": TV_CATS})
        for alias in (aliases or [])[:2]:
            strategies.append({"query": f"{alias.strip()} {tag}", "type": "search", "categories": TV_CATS})
        return strategies

    if scope == "season" and season is not None:
        tag = f"S{int(season):02d}"
        if tvdb_id:
            strategies.append(
                {"query": f"{{TvdbId:{int(tvdb_id)}}} {{Season:{int(season)}}}", "type": "tvsearch", "categories": TV_CATS}
            )
        strategies.append({"query": f"{clean_title} {tag}", "type": "search", "categories": TV_CATS})
        strategies.append({"query": f"{clean_title} Season {int(season)}", "type": "search", "categories": TV_CATS})
        return strategies

    if scope == "season" and season is None:
        if tvdb_id:
            strategies.append(
                {"query": f"{{TvdbId:{int(tvdb_id)}}}", "type": "tvsearch", "categories": TV_CATS}
            )
        elif imdb_n:
            strategies.append(
                {"query": f"{{ImdbId:tt{imdb_n}}}", "type": "tvsearch", "categories": TV_CATS}
            )
        strategies.append({"query": f"{clean_title} Complete", "type": "search", "categories": TV_CATS})
        strategies.append({"query": clean_title, "type": "search", "categories": TV_CATS})
        for alias in (aliases or [])[:1]:
            if alias.strip().lower() != clean_title.lower():
                strategies.append({"query": alias.strip(), "type": "search", "categories": TV_CATS})
        return strategies

    strategies.append({"query": clean_title, "type": "search", "categories": TV_CATS})
    return strategies


def project_result(raw: dict[str, Any]) -> dict[str, Any] | None:
    if str(raw.get("protocol") or "").lower() != "torrent":
        return None
    dl_url = raw.get("downloadUrl") or raw.get("magnetUrl") or ""
    if not dl_url:
        return None
    title = str(raw.get("title") or "").strip()
    if not title:
        return None
    return {
        "title": title,
        "guid": str(raw.get("guid") or dl_url),
        "download_url": str(dl_url),
        "magnet_url": str(raw.get("magnetUrl") or ""),
        "info_url": str(raw.get("infoUrl") or ""),
        "indexer": str(raw.get("indexer") or ""),
        "indexer_id": raw.get("indexerId"),
        "size_bytes": int(raw.get("size") or 0),
        "seeders": int(raw.get("seeders") or 0),
        "leechers": int(raw.get("leechers") or 0),
        "publish_date": str(raw.get("publishDate") or ""),
        "categories": [c.get("id") for c in (raw.get("categories") or []) if isinstance(c, dict)],
    }


class ProwlarrClient:
    def __init__(self, settings: SettingsStore, http: httpx.AsyncClient | None = None):
        self.settings = settings
        self._http = http

    @property
    def base_url(self) -> str:
        return str(self.settings.get("prowlarr.url") or "").strip().rstrip("/")

    @property
    def api_key(self) -> str:
        return str(self.settings.get("prowlarr.api_key") or "").strip()

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)

    async def _get(self, path: str, params: dict[str, Any] | list[tuple[str, Any]] | None = None) -> Any:
        if not self.configured:
            raise RuntimeError("Prowlarr is not configured")
        headers = {"X-Api-Key": self.api_key}
        url = f"{self.base_url}{path}"
        if self._http is not None:
            r = await self._http.get(url, headers=headers, params=params, timeout=30.0)
        else:
            async with httpx.AsyncClient(timeout=30.0) as client:
                r = await client.get(url, headers=headers, params=params)
        r.raise_for_status()
        return r.json()

    async def test_connection(self) -> tuple[bool, str]:
        if not self.configured:
            return False, "Prowlarr URL or API key not set"
        try:
            status = await self._get("/api/v1/system/status")
            ver = status.get("version") or "ok"
            indexers = await self._get("/api/v1/indexer")
            enabled = sum(1 for i in (indexers or []) if i.get("enable"))
            return True, f"Prowlarr {ver} ({enabled} enabled indexers)"
        except Exception as exc:
            return False, f"Prowlarr error: {exc}"

    async def search(
        self,
        scope: str,
        title: str,
        *,
        year: int | None = None,
        season: int | None = None,
        episode: int | None = None,
        absolute: int | None = None,
        imdb_id: str | None = None,
        tmdb_id: int | None = None,
        tvdb_id: int | None = None,
        aliases: list[str] | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        if not self.configured:
            return []
        cap = int(limit or self.settings.get("prowlarr.search_limit", 100) or 100)
        strategies = build_search_queries(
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

        async def _run_one(strat: dict[str, Any]) -> list[dict[str, Any]]:
            params: list[tuple[str, Any]] = [
                ("query", strat["query"]),
                ("type", strat["type"]),
                ("limit", cap),
            ]
            for cat in strat.get("categories") or []:
                params.append(("categories", cat))
            try:
                rows = await self._get("/api/v1/search", params=params)
                return rows if isinstance(rows, list) else []
            except Exception:
                return []

        batches = await asyncio.gather(*[_run_one(s) for s in strategies])
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for batch in batches:
            for raw in batch:
                proj = project_result(raw)
                if not proj:
                    continue
                dedupe = proj["guid"]
                if dedupe not in seen:
                    seen.add(dedupe)
                    out.append(proj)
        return out[:cap]

    async def fetch_rss(self, *, categories: list[int] | None = None, limit: int = 100) -> list[dict[str, Any]]:
        if not self.configured:
            return []
        params: list[tuple[str, Any]] = [("type", "search"), ("limit", limit)]
        for cat in (categories or MOVIE_CATS + TV_CATS):
            params.append(("categories", cat))
        rows = await self._get("/api/v1/search", params=params)
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in (rows if isinstance(rows, list) else []):
            proj = project_result(raw)
            if proj and proj["guid"] not in seen:
                seen.add(proj["guid"])
                out.append(proj)
        return out
