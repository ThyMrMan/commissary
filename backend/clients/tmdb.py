"""On-demand async TMDB client with SQLite caching and strict match_guard rules."""

from __future__ import annotations

from typing import Any

import httpx

from backend.config import SettingsStore
from backend.db import Database
from backend.domain.release_parse import normalize_title

TMDB_BASE = "https://api.themoviedb.org/3"
TMDB_IMG = "https://image.tmdb.org/t/p/w500"


def _same_title(a: str | None, b: str | None) -> bool:
    ka, kb = normalize_title(a), normalize_title(b)
    return bool(ka and kb and (ka == kb or ka.replace(" ", "") == kb.replace(" ", "")))


def _year_of(date_str: str | None) -> int | None:
    s = str(date_str or "")[:4]
    return int(s) if s.isdigit() else None


class TMDBClient:
    def __init__(self, settings: SettingsStore, db: Database, http: httpx.AsyncClient | None = None):
        self.settings = settings
        self.db = db
        self._http = http

    @property
    def api_key(self) -> str:
        return str(self.settings.get("tmdb.api_key") or "").strip()

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.api_key:
            raise RuntimeError("TMDB API key is not configured")
        q = {"api_key": self.api_key, **(params or {})}
        if self._http is not None:
            r = await self._http.get(f"{TMDB_BASE}{path}", params=q, timeout=15.0)
        else:
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.get(f"{TMDB_BASE}{path}", params=q)
        r.raise_for_status()
        data = r.json()
        return data if isinstance(data, dict) else {}

    async def test_connection(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, "No TMDB API key configured"
        try:
            await self._get("/configuration")
            return True, "TMDB connection OK"
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 401:
                return False, "Invalid TMDB API key"
            return False, f"TMDB HTTP {exc.response.status_code}"
        except Exception as exc:
            return False, f"TMDB unreachable: {exc}"

    def _project_card(self, item: dict[str, Any], forced_kind: str | None = None) -> dict[str, Any] | None:
        mtype = forced_kind or item.get("media_type")
        if mtype == "tv":
            kind = "show"
        elif mtype == "movie":
            kind = "movie"
        else:
            return None
        title = item.get("title") if kind == "movie" else item.get("name")
        date = item.get("release_date") if kind == "movie" else item.get("first_air_date")
        poster = item.get("poster_path")
        return {
            "kind": kind,
            "tmdb_id": int(item["id"]),
            "title": title or "",
            "original_title": item.get("original_title") if kind == "movie" else item.get("original_name"),
            "year": _year_of(date),
            "overview": item.get("overview") or "",
            "poster_url": f"{TMDB_IMG}{poster}" if poster else None,
            "vote_average": item.get("vote_average"),
        }

    async def search_multi(self, query: str, *, max_pages: int = 2) -> list[dict[str, Any]]:
        q = query.strip()
        if not q or not self.configured:
            return []
        cache_key = f"tmdb:search:{q.lower()}:{max_pages}"
        cached = self.db.cache_get(cache_key)
        if cached is not None:
            return cached
        out: list[dict[str, Any]] = []
        seen: set[tuple[str, int]] = set()
        for page in range(1, max(1, min(max_pages, 3)) + 1):
            data = await self._get("/search/multi", {"query": q, "page": page, "include_adult": "false"})
            for raw in data.get("results") or []:
                card = self._project_card(raw)
                if not card:
                    continue
                key = (card["kind"], card["tmdb_id"])
                if key not in seen:
                    seen.add(key)
                    out.append(card)
            if page >= int(data.get("total_pages") or 1):
                break
        self.db.cache_set(cache_key, out, ttl_seconds=1800)
        return out

    async def trending(self, media_type: str = "all") -> list[dict[str, Any]]:
        if not self.configured:
            return []
        mt = media_type if media_type in ("all", "movie", "tv") else "all"
        cache_key = f"tmdb:trending:{mt}"
        cached = self.db.cache_get(cache_key)
        if cached is not None:
            return cached
        data = await self._get(f"/trending/{mt}/week")
        forced = None if mt == "all" else mt
        out = [c for raw in (data.get("results") or []) if (c := self._project_card(raw, forced))]
        self.db.cache_set(cache_key, out, ttl_seconds=3600)
        return out

    async def movie_details(self, tmdb_id: int) -> dict[str, Any]:
        cache_key = f"tmdb:movie:{tmdb_id}"
        cached = self.db.cache_get(cache_key)
        if cached is not None:
            return cached
        data = await self._get(f"/movie/{int(tmdb_id)}", {"append_to_response": "external_ids,alternative_titles"})
        ext = data.get("external_ids") or {}
        alts = [t.get("title") for t in ((data.get("alternative_titles") or {}).get("titles") or []) if t.get("title")]
        poster = data.get("poster_path")
        res = {
            "kind": "movie",
            "tmdb_id": int(data["id"]),
            "imdb_id": ext.get("imdb_id") or data.get("imdb_id"),
            "title": data.get("title") or "",
            "original_title": data.get("original_title") or "",
            "year": _year_of(data.get("release_date")),
            "release_date": data.get("release_date") or "",
            "runtime_minutes": data.get("runtime"),
            "overview": data.get("overview") or "",
            "poster_url": f"{TMDB_IMG}{poster}" if poster else None,
            "genres": [g.get("name") for g in (data.get("genres") or []) if g.get("name")],
            "aliases": list(dict.fromkeys([a for a in [data.get("original_title"), *alts] if a])),
        }
        self.db.cache_set(cache_key, res, ttl_seconds=43200)
        return res

    async def show_details(self, tmdb_id: int) -> dict[str, Any]:
        cache_key = f"tmdb:show:{tmdb_id}"
        cached = self.db.cache_get(cache_key)
        if cached is not None:
            return cached
        data = await self._get(f"/tv/{int(tmdb_id)}", {"append_to_response": "external_ids,alternative_titles"})
        ext = data.get("external_ids") or {}
        alts = [t.get("title") for t in ((data.get("alternative_titles") or {}).get("results") or []) if t.get("title")]
        poster = data.get("poster_path")
        genres = [g.get("name") for g in (data.get("genres") or []) if g.get("name")]
        origin = data.get("origin_country") or []
        is_anime = "Animation" in genres and ("JP" in origin or data.get("original_language") == "ja")
        seasons = [
            {
                "season_number": int(s["season_number"]),
                "name": s.get("name") or f"Season {s['season_number']}",
                "episode_count": int(s.get("episode_count") or 0),
                "air_date": s.get("air_date") or "",
            }
            for s in (data.get("seasons") or [])
            if s.get("season_number") is not None
        ]
        res = {
            "kind": "show",
            "tmdb_id": int(data["id"]),
            "tvdb_id": int(ext["tvdb_id"]) if ext.get("tvdb_id") else None,
            "imdb_id": ext.get("imdb_id"),
            "title": data.get("name") or "",
            "original_title": data.get("original_name") or "",
            "year": _year_of(data.get("first_air_date")),
            "status": data.get("status") or "",
            "overview": data.get("overview") or "",
            "poster_url": f"{TMDB_IMG}{poster}" if poster else None,
            "genres": genres,
            "is_anime_hint": is_anime,
            "seasons": seasons,
            "aliases": list(dict.fromkeys([a for a in [data.get("original_name"), *alts] if a])),
        }
        self.db.cache_set(cache_key, res, ttl_seconds=43200)
        return res

    async def season_episodes(self, tmdb_id: int, season_number: int) -> list[dict[str, Any]]:
        cache_key = f"tmdb:season:{tmdb_id}:{season_number}"
        cached = self.db.cache_get(cache_key)
        if cached is not None:
            return cached
        data = await self._get(f"/tv/{int(tmdb_id)}/season/{int(season_number)}")
        eps = [
            {
                "season_number": int(e.get("season_number", season_number)),
                "episode_number": int(e["episode_number"]),
                "title": e.get("name") or "",
                "air_date": e.get("air_date") or "",
                "runtime_minutes": e.get("runtime"),
            }
            for e in (data.get("episodes") or [])
            if e.get("episode_number") is not None
        ]
        self.db.cache_set(cache_key, eps, ttl_seconds=21600)
        return eps

    async def find_by_external_id(
        self, kind: str, *, imdb_id: str | None = None, tvdb_id: int | None = None
    ) -> int | None:
        if not self.configured:
            return None
        result_key = "movie_results" if kind == "movie" else "tv_results"
        tries: list[tuple[str, str]] = []
        if imdb_id:
            tries.append((str(imdb_id).strip(), "imdb_id"))
        if kind != "movie" and tvdb_id:
            tries.append((str(int(tvdb_id)), "tvdb_id"))
        for ext_val, src in tries:
            data = await self._get(f"/find/{ext_val}", {"external_source": src})
            hits = [h for h in (data.get(result_key) or []) if h.get("id") is not None]
            if len(hits) == 1:
                return int(hits[0]["id"])
        return None

    async def match_strict(
        self,
        kind: str,
        title: str,
        year: int | None = None,
        *,
        imdb_id: str | None = None,
        tvdb_id: int | None = None,
    ) -> int | None:
        """Resolve TMDB ID strictly: /find by IMDb/TVDB first, else exact title + ±1 year match."""
        found = await self.find_by_external_id(kind, imdb_id=imdb_id, tvdb_id=tvdb_id)
        if found is not None:
            return found
        if not title or not self.configured:
            return None
        path = "/search/movie" if kind == "movie" else "/search/tv"
        year_key = "year" if kind == "movie" else "first_air_date_year"
        rounds = ([{year_key: year}] if year else []) + [{}]
        for extra in rounds:
            data = await self._get(path, {"query": title, **extra})
            cands = []
            for r in data.get("results") or []:
                names = [r.get("title"), r.get("name"), r.get("original_title"), r.get("original_name")]
                if not any(_same_title(title, n) for n in names if n):
                    continue
                ry = _year_of(r.get("release_date") if kind == "movie" else r.get("first_air_date"))
                if year and ry and abs(ry - year) > 1:
                    continue
                cands.append(int(r["id"]))
            if len(cands) == 1:
                return cands[0]
        return None
