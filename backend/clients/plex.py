"""Async Plex client: OAuth PIN sign-in, library scanning, and targeted section refresh."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx

from backend.config import SettingsStore

PLEX_TV = "https://plex.tv/api/v2"
PLEX_AUTH_APP = "https://app.plex.tv/auth#"


@dataclass(frozen=True)
class PlexAccount:
    account_id: str
    username: str
    thumb: str | None
    is_owner: bool
    has_server_access: bool


def _plex_headers(client_id: str, token: str | None = None) -> dict[str, str]:
    h = {
        "Accept": "application/json",
        "X-Plex-Product": "Commissary",
        "X-Plex-Version": "2.0",
        "X-Plex-Client-Identifier": client_id,
        "X-Plex-Platform": "Web",
    }
    if token:
        h["X-Plex-Token"] = token
    return h


def _parse_guids(guids: list[dict[str, Any]] | None) -> dict[str, Any]:
    out: dict[str, Any] = {"tmdb_id": None, "tvdb_id": None, "imdb_id": None}
    for g in guids or []:
        gid = str(g.get("id") or "")
        if gid.startswith("tmdb://"):
            val = gid[7:].split("?")[0]
            if val.isdigit():
                out["tmdb_id"] = int(val)
        elif gid.startswith("tvdb://"):
            val = gid[7:].split("?")[0]
            if val.isdigit():
                out["tvdb_id"] = int(val)
        elif gid.startswith("imdb://"):
            out["imdb_id"] = gid[7:].split("?")[0]
    return out


class PlexClient:
    def __init__(self, settings: SettingsStore, http: httpx.AsyncClient | None = None):
        self.settings = settings
        self._http = http

    @property
    def base_url(self) -> str:
        return str(self.settings.get("plex.url") or "").strip().rstrip("/")

    @property
    def token(self) -> str:
        return str(self.settings.get("plex.token") or "").strip()

    @property
    def client_id(self) -> str:
        return str(self.settings.get("plex.client_id") or "commissary-v2")

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.token)

    @staticmethod
    def _is_ip_url(url: str) -> bool:
        host = urlparse(url).hostname or ""
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            return False

    async def _req(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        if self._http is not None:
            r = await self._http.request(method, url, timeout=25.0, **kwargs)
            r.raise_for_status()
            return r

        is_plex_cloud = url.startswith(PLEX_TV)
        # Plex's local TLS cert is issued for *.plex.direct, not raw LAN IPs;
        # keep strict TLS on plex.tv cloud endpoints.
        verify = True if is_plex_cloud else (not self._is_ip_url(url))
        try:
            async with httpx.AsyncClient(timeout=25.0, verify=verify) as client:
                r = await client.request(method, url, **kwargs)
            r.raise_for_status()
            return r
        except httpx.RemoteProtocolError:
            # Plex "Secure connections = Required" drops plain http:// with empty response;
            # retry automatically over https:// for local server URLs.
            if not is_plex_cloud and url.startswith("http://"):
                https_url = "https://" + url[7:]
                async with httpx.AsyncClient(timeout=25.0, verify=not self._is_ip_url(https_url)) as client:
                    r = await client.request(method, https_url, **kwargs)
                r.raise_for_status()
                return r
            raise

    # ── Plex OAuth PIN Sign-In ──────────────────────────────────────────────

    async def start_pin(self, forward_url: str = "") -> dict[str, Any]:
        r = await self._req(
            "POST",
            f"{PLEX_TV}/pins",
            params={"strong": "true"},
            headers=_plex_headers(self.client_id),
        )
        data = r.json()
        pin_id = int(data["id"])
        code = str(data["code"])
        q: dict[str, str] = {
            "clientID": self.client_id,
            "code": code,
            "context[device][product]": "Commissary",
        }
        if forward_url:
            q["forwardUrl"] = forward_url
        auth_url = f"{PLEX_AUTH_APP}?{urlencode(q)}"
        return {"pin_id": pin_id, "code": code, "auth_url": auth_url}

    async def check_pin(self, pin_id: int) -> str | None:
        r = await self._req(
            "GET",
            f"{PLEX_TV}/pins/{int(pin_id)}",
            headers=_plex_headers(self.client_id),
        )
        token = (r.json() or {}).get("authToken")
        return str(token) if token else None

    async def resolve_account(self, account_token: str) -> PlexAccount:
        headers = _plex_headers(self.client_id, account_token)
        user_resp = await self._req("GET", f"{PLEX_TV}/user", headers=headers)
        u = user_resp.json() or {}
        machine_id = str(self.settings.get("plex.machine_id") or "").strip()
        is_owner = False
        has_access = not bool(machine_id)

        if machine_id:
            res_resp = await self._req(
                "GET",
                f"{PLEX_TV}/resources",
                params={"includeHttps": "1", "includeRelay": "1"},
                headers=headers,
            )
            for res in res_resp.json() or []:
                if str(res.get("clientIdentifier") or "") == machine_id:
                    has_access = True
                    is_owner = bool(res.get("owned"))
                    break

        return PlexAccount(
            account_id=str(u.get("id") or ""),
            username=str(u.get("username") or u.get("title") or u.get("email") or "plex_user"),
            thumb=u.get("thumb"),
            is_owner=is_owner,
            has_server_access=has_access,
        )

    # ── Plex Server Library Operations ──────────────────────────────────────

    async def test_connection(self) -> tuple[bool, str, str]:
        """Returns (ok, message, machine_id)."""
        if not self.configured:
            return False, "Plex URL or token not set", ""
        try:
            r = await self._req("GET", f"{self.base_url}/", headers=_plex_headers(self.client_id, self.token))
            mc = (r.json() or {}).get("MediaContainer") or {}
            name = mc.get("friendlyName") or "Plex"
            mid = str(mc.get("machineIdentifier") or "")
            if mid:
                self.settings.set("plex.machine_id", mid)
            return True, f"Connected to {name}", mid
        except Exception as exc:
            return False, f"Plex error: {exc}", ""

    async def list_sections(self) -> list[dict[str, Any]]:
        if not self.configured:
            return []
        r = await self._req(
            "GET",
            f"{self.base_url}/library/sections",
            headers=_plex_headers(self.client_id, self.token),
        )
        dirs = ((r.json() or {}).get("MediaContainer") or {}).get("Directory") or []
        out: list[dict[str, Any]] = []
        for d in dirs:
            t = str(d.get("type") or "")
            if t not in ("movie", "show"):
                continue
            locs = [loc.get("path") for loc in (d.get("Location") or []) if loc.get("path")]
            out.append(
                {
                    "key": str(d.get("key") or ""),
                    "title": str(d.get("title") or ""),
                    "kind": "movie" if t == "movie" else "show",
                    "locations": locs,
                }
            )
        return out

    async def scan_movies(self, section_key: str) -> list[dict[str, Any]]:
        r = await self._req(
            "GET",
            f"{self.base_url}/library/sections/{section_key}/all",
            params={"includeGuids": "1"},
            headers=_plex_headers(self.client_id, self.token),
        )
        items = ((r.json() or {}).get("MediaContainer") or {}).get("Metadata") or []
        out: list[dict[str, Any]] = []
        for it in items:
            guids = _parse_guids(it.get("Guid"))
            media = (it.get("Media") or [{}])[0]
            part = (media.get("Part") or [{}])[0]
            res_raw = str(media.get("videoResolution") or "").lower()
            res = "2160p" if res_raw in ("4k", "2160") else (f"{res_raw}p" if res_raw.isdigit() else None)
            out.append(
                {
                    "plex_rating_key": str(it.get("ratingKey") or ""),
                    "title": str(it.get("title") or ""),
                    "original_title": it.get("originalTitle"),
                    "year": int(it["year"]) if it.get("year") else None,
                    "overview": it.get("summary") or "",
                    "runtime_minutes": int(int(it["duration"]) / 60000) if it.get("duration") else None,
                    "tmdb_id": guids["tmdb_id"],
                    "imdb_id": guids["imdb_id"],
                    "file_path": part.get("file"),
                    "size_bytes": int(part.get("size") or 0),
                    "resolution": res,
                }
            )
        return out

    async def scan_shows(self, section_key: str) -> list[dict[str, Any]]:
        r = await self._req(
            "GET",
            f"{self.base_url}/library/sections/{section_key}/all",
            params={"includeGuids": "1"},
            headers=_plex_headers(self.client_id, self.token),
        )
        shows = ((r.json() or {}).get("MediaContainer") or {}).get("Metadata") or []
        out: list[dict[str, Any]] = []
        for s in shows:
            rkey = str(s.get("ratingKey") or "")
            guids = _parse_guids(s.get("Guid"))
            ep_resp = await self._req(
                "GET",
                f"{self.base_url}/library/metadata/{rkey}/allLeaves",
                headers=_plex_headers(self.client_id, self.token),
            )
            leaves = ((ep_resp.json() or {}).get("MediaContainer") or {}).get("Metadata") or []
            episodes: list[dict[str, Any]] = []
            for ep in leaves:
                if ep.get("parentIndex") is None or ep.get("index") is None:
                    continue
                media = (ep.get("Media") or [{}])[0]
                part = (media.get("Part") or [{}])[0]
                res_raw = str(media.get("videoResolution") or "").lower()
                res = "2160p" if res_raw in ("4k", "2160") else (f"{res_raw}p" if res_raw.isdigit() else None)
                episodes.append(
                    {
                        "season_number": int(ep["parentIndex"]),
                        "episode_number": int(ep["index"]),
                        "title": str(ep.get("title") or ""),
                        "air_date": str(ep.get("originallyAvailableAt") or "")[:10],
                        "runtime_minutes": int(int(ep["duration"]) / 60000) if ep.get("duration") else None,
                        "file_path": part.get("file"),
                        "size_bytes": int(part.get("size") or 0),
                        "resolution": res,
                    }
                )
            out.append(
                {
                    "plex_rating_key": rkey,
                    "title": str(s.get("title") or ""),
                    "original_title": s.get("originalTitle"),
                    "year": int(s["year"]) if s.get("year") else None,
                    "overview": s.get("summary") or "",
                    "tmdb_id": guids["tmdb_id"],
                    "tvdb_id": guids["tvdb_id"],
                    "imdb_id": guids["imdb_id"],
                    "episodes": episodes,
                }
            )
        return out

    async def refresh_section(self, section_key: str, *, path: str | None = None) -> bool:
        if not self.configured or not section_key:
            return False
        params: dict[str, str] = {}
        if path:
            params["path"] = path
        try:
            await self._req(
                "GET",
                f"{self.base_url}/library/sections/{section_key}/refresh",
                params=params,
                headers=_plex_headers(self.client_id, self.token),
            )
            return True
        except Exception:
            return False
