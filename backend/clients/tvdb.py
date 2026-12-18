"""Async TVDB API v4 client for per-show episode ordering and anime absolute numbering."""

from __future__ import annotations

import time
from typing import Any

import httpx

from backend.config import SettingsStore
from backend.db import Database

TVDB_BASE = "https://api4.thetvdb.com/v4"


class TVDBClient:
    def __init__(self, settings: SettingsStore, db: Database, http: httpx.AsyncClient | None = None):
        self.settings = settings
        self.db = db
        self._http = http
        self._token: str = ""
        self._token_expires: float = 0.0

    @property
    def api_key(self) -> str:
        return str(self.settings.get("tvdb.api_key") or "").strip()

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        if self._http is not None:
            r = await self._http.request(method, f"{TVDB_BASE}{path}", timeout=15.0, **kwargs)
        else:
            async with httpx.AsyncClient(timeout=15.0) as client:
                r = await client.request(method, f"{TVDB_BASE}{path}", **kwargs)
        r.raise_for_status()
        data = r.json()
        return data if isinstance(data, dict) else {}

    async def _ensure_token(self) -> str:
        if not self.api_key:
            raise RuntimeError("TVDB API key is not configured")
        if self._token and time.monotonic() < self._token_expires:
            return self._token
        data = await self._request("POST", "/login", json={"apikey": self.api_key})
        token = str((data.get("data") or {}).get("token") or "")
        if not token:
            raise RuntimeError("TVDB login returned no token")
        self._token = token
        # TVDB v4 tokens last ~30 days; refresh every 12h safely
        self._token_expires = time.monotonic() + 43200
        return token

    async def test_connection(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, "No TVDB API key configured"
        try:
            self._token = ""
            await self._ensure_token()
            return True, "TVDB v4 connection OK"
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 401:
                return False, "Invalid TVDB API key"
            return False, f"TVDB HTTP {exc.response.status_code}"
        except Exception as exc:
            return False, f"TVDB unreachable: {exc}"

    async def series_episodes(self, tvdb_id: int, *, season_type: str = "default") -> list[dict[str, Any]]:
        """Fetch paginated episodes for a TVDB series (season_type: default | absolute | dvd)."""
        if not self.configured:
            return []
        cache_key = f"tvdb:eps:{int(tvdb_id)}:{season_type}"
        cached = self.db.cache_get(cache_key)
        if cached is not None:
            return cached

        token = await self._ensure_token()
        headers = {"Authorization": f"Bearer {token}"}
        out: list[dict[str, Any]] = []
        page = 0
        while page < 25:
            data = await self._request(
                "GET",
                f"/series/{int(tvdb_id)}/episodes/{season_type}",
                headers=headers,
                params={"page": page},
            )
            eps = (data.get("data") or {}).get("episodes") or []
            if not eps:
                break
            for ep in eps:
                if ep.get("seasonNumber") is None or ep.get("number") is None:
                    continue
                out.append(
                    {
                        "season_number": int(ep["seasonNumber"]),
                        "episode_number": int(ep["number"]),
                        "absolute_number": int(ep["absoluteNumber"])
                        if ep.get("absoluteNumber") not in (None, "", 0)
                        else None,
                        "title": ep.get("name") or "",
                        "air_date": str(ep.get("aired") or "")[:10],
                        "runtime_minutes": ep.get("runtime"),
                    }
                )
            links = data.get("links") or {}
            if not links.get("next"):
                break
            page += 1

        # Fill missing absolute numbers via sequential count across aired seasons > 0
        running_abs = 0
        for ep in sorted(out, key=lambda e: (e["season_number"], e["episode_number"])):
            if ep["season_number"] > 0:
                running_abs += 1
                if ep["absolute_number"] is None:
                    ep["absolute_number"] = running_abs

        self.db.cache_set(cache_key, out, ttl_seconds=43200)
        return out

    async def sync_show_numbering(self, show_id: int, tvdb_id: int) -> int:
        """Populate tvdb_season, tvdb_episode, and absolute_number on local episodes rows."""
        eps = await self.series_episodes(tvdb_id, season_type="default")
        if not eps:
            return 0
        updated = 0
        with self.db.write() as conn:
            for ep in eps:
                cur = conn.execute(
                    """INSERT INTO episodes
                       (show_id, season_number, episode_number, absolute_number, tvdb_season, tvdb_episode,
                        title, air_date, runtime_minutes, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                       ON CONFLICT(show_id, season_number, episode_number) DO UPDATE SET
                           absolute_number = COALESCE(excluded.absolute_number, episodes.absolute_number),
                           tvdb_season = excluded.tvdb_season,
                           tvdb_episode = excluded.tvdb_episode,
                           title = CASE WHEN episodes.title IS NULL OR episodes.title = '' THEN excluded.title ELSE episodes.title END,
                           air_date = CASE WHEN episodes.air_date IS NULL OR episodes.air_date = '' THEN excluded.air_date ELSE episodes.air_date END,
                           updated_at = datetime('now')""",
                    (
                        show_id,
                        ep["season_number"],
                        ep["episode_number"],
                        ep["absolute_number"],
                        ep["season_number"],
                        ep["episode_number"],
                        ep["title"],
                        ep["air_date"],
                        ep["runtime_minutes"],
                    ),
                )
                updated += cur.rowcount
        return updated
