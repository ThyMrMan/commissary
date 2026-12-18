"""Async qBittorrent Web API v2 client (v4 & v5 compatible)."""

from __future__ import annotations

import asyncio
import base64
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

from backend.config import SettingsStore

_BTIH_HEX = re.compile(r"^[0-9a-f]{40}$", re.I)
_BTIH_B32 = re.compile(r"^[A-Z2-7]{32}$", re.I)

_COMPLETED_STATES = frozenset(
    {"uploading", "stalledUP", "queuedUP", "pausedUP", "stoppedUP", "forcedUP", "checkingUP"}
)
_FAILED_STATES = frozenset({"error", "missingFiles"})
_MOVING_STATES = frozenset({"moving", "checkingDL", "checkingResumeData"})


def extract_magnet_hash(url_or_magnet: str | None) -> str | None:
    if not url_or_magnet or not str(url_or_magnet).lower().startswith("magnet:"):
        return None
    qs = parse_qs(urlparse(str(url_or_magnet)).query)
    for xt in qs.get("xt") or []:
        low = xt.lower()
        if low.startswith("urn:btih:"):
            raw = xt[9:].strip()
            if _BTIH_HEX.match(raw):
                return raw.lower()
            if _BTIH_B32.match(raw):
                try:
                    return base64.b32decode(raw.upper()).hex().lower()
                except Exception:
                    return None
    return None


def map_torrent_path(
    reported_path: str,
    *,
    mapping_from: str = "",
    mapping_to: str = "",
    fallback_roots: list[str] | None = None,
    torrent_name: str = "",
) -> str | None:
    """Translate qBittorrent's reported content_path to Commissary's container path."""
    path = str(reported_path or "").strip()
    if path and mapping_from and mapping_to:
        norm_p = path.replace("\\", "/")
        norm_f = mapping_from.replace("\\", "/").rstrip("/")
        norm_t = mapping_to.replace("\\", "/").rstrip("/")
        if norm_p == norm_f or norm_p.startswith(norm_f + "/"):
            path = norm_t + norm_p[len(norm_f) :]
    if path and os.path.exists(path):
        return path

    # Fallback: check configured download roots (and 1-level category subfolders) by name
    target_name = torrent_name or os.path.basename(path.replace("\\", "/"))
    if not target_name:
        return path or None
    for root in fallback_roots or []:
        if not root or not os.path.isdir(root):
            continue
        direct = os.path.join(root, target_name)
        if os.path.exists(direct):
            return direct
        try:
            for entry in os.scandir(root):
                if entry.is_dir():
                    nested = os.path.join(entry.path, target_name)
                    if os.path.exists(nested):
                        return nested
        except OSError:
            continue
    return path or None


class QBittorrentClient:
    def __init__(self, settings: SettingsStore, http: httpx.AsyncClient | None = None):
        self.settings = settings
        self._external_http = http
        self._client: httpx.AsyncClient | None = None
        self._logged_in = False

    @property
    def base_url(self) -> str:
        return str(self.settings.get("qbittorrent.url") or "").strip().rstrip("/")

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    def _http(self) -> httpx.AsyncClient:
        if self._external_http is not None:
            return self._external_http
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=20.0, follow_redirects=True)
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
            self._logged_in = False

    async def _login(self) -> bool:
        username = str(self.settings.get("qbittorrent.username") or "")
        password = str(self.settings.get("qbittorrent.password") or "")
        r = await self._http().post(
            f"{self.base_url}/api/v2/auth/login",
            data={"username": username, "password": password},
            headers={"Referer": self.base_url, "Origin": self.base_url},
        )
        # qBittorrent <= 5.1 returns 200 "Ok."; qBittorrent 5.2+ returns 204 No Content
        ok = r.status_code == 204 or (r.status_code == 200 and r.text.strip().lower() == "ok.")
        self._logged_in = ok
        return ok

    async def _call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        if not self.configured:
            raise RuntimeError("qBittorrent URL is not configured")
        if not self._logged_in:
            await self._login()
        url = f"{self.base_url}{path}"
        r = await self._http().request(method, url, **kwargs)
        if r.status_code == 403:
            if await self._login():
                r = await self._http().request(method, url, **kwargs)
        r.raise_for_status()
        return r

    async def test_connection(self) -> tuple[bool, str]:
        if not self.configured:
            return False, "qBittorrent URL not set"
        try:
            self._logged_in = False
            if not await self._login():
                return False, "qBittorrent login failed (check username/password)"
            r = await self._call("GET", "/api/v2/app/version")
            return True, f"qBittorrent {r.text.strip()}"
        except Exception as exc:
            return False, f"qBittorrent error: {exc}"

    async def list_torrents(
        self, *, hashes: list[str] | None = None, category: str | None = None
    ) -> list[dict[str, Any]]:
        params: dict[str, str] = {}
        if hashes:
            params["hashes"] = "|".join(h.lower() for h in hashes)
        if category:
            params["category"] = category
        r = await self._call("GET", "/api/v2/torrents/info", params=params)
        rows = r.json()
        if not isinstance(rows, list):
            return []
        return [self._normalize_torrent(t) for t in rows]

    @staticmethod
    def _normalize_torrent(t: dict[str, Any]) -> dict[str, Any]:
        raw_state = str(t.get("state") or "")
        progress = float(t.get("progress") or 0.0)
        if raw_state in _FAILED_STATES:
            norm_state = "failed"
        elif raw_state in _MOVING_STATES:
            norm_state = "moving"
        elif raw_state in _COMPLETED_STATES or progress >= 0.9999:
            norm_state = "completed"
        else:
            norm_state = "downloading"
        return {
            "hash": str(t.get("hash") or "").lower(),
            "name": str(t.get("name") or ""),
            "state": norm_state,
            "raw_state": raw_state,
            "progress": round(progress * 100.0, 2),
            "size_bytes": int(t.get("size") or t.get("total_size") or 0),
            "dlspeed": int(t.get("dlspeed") or 0),
            "ratio": float(t.get("ratio") or 0.0),
            "seeding_time": int(t.get("seeding_time") or 0),
            "content_path": str(t.get("content_path") or t.get("save_path") or ""),
            "save_path": str(t.get("save_path") or ""),
            "category": str(t.get("category") or ""),
            "num_seeds": int(t.get("num_seeds") or 0),
        }

    async def list_files(self, torrent_hash: str) -> list[str]:
        r = await self._call("GET", "/api/v2/torrents/files", params={"hash": torrent_hash.lower()})
        rows = r.json()
        if not isinstance(rows, list):
            return []
        return [str(f.get("name")) for f in rows if isinstance(f, dict) and f.get("name")]

    async def add_torrent(
        self,
        download_url: str,
        *,
        category: str = "",
        save_path: str = "",
        ratio_limit: float = 0.0,
        seeding_time_minutes: int = 0,
    ) -> str | None:
        known_hash = extract_magnet_hash(download_url)
        before_hashes: set[str] = set()
        if not known_hash:
            existing = await self.list_torrents()
            before_hashes = {t["hash"] for t in existing}

        data: dict[str, Any] = {"urls": download_url}
        if category:
            data["category"] = category
        if save_path:
            data["savepath"] = save_path
        if self.settings.get("qbittorrent.start_torrents", True):
            data["paused"] = "false"
            data["stopped"] = "false"
        if ratio_limit > 0:
            data["ratioLimit"] = str(ratio_limit)
        if seeding_time_minutes > 0:
            data["seedingTimeLimit"] = str(seeding_time_minutes)

        r = await self._call("POST", "/api/v2/torrents/add", data=data)
        if r.text.strip().lower() == "fails.":
            return None

        if known_hash:
            return known_hash

        # Poll briefly to identify newly added torrent hash (e.g. Prowlarr HTTP download URL)
        for _ in range(6):
            await asyncio.sleep(0.5)
            after = await self.list_torrents()
            added = [t["hash"] for t in after if t["hash"] not in before_hashes]
            if added:
                return added[0]
        return None

    async def remove_torrent(self, torrent_hash: str, *, delete_files: bool = True) -> bool:
        try:
            await self._call(
                "POST",
                "/api/v2/torrents/delete",
                data={"hashes": torrent_hash.lower(), "deleteFiles": "true" if delete_files else "false"},
            )
            return True
        except Exception:
            return False

    async def pause_torrent(self, torrent_hash: str) -> bool:
        """Pause/stop torrent (tries qBit v5 /stop first, falls back to v4 /pause)."""
        for endpoint in ("/api/v2/torrents/stop", "/api/v2/torrents/pause"):
            try:
                await self._call("POST", endpoint, data={"hashes": torrent_hash.lower()})
                return True
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    continue
                return False
            except Exception:
                return False
        return False

    async def set_share_limits(
        self, torrent_hash: str, *, ratio_limit: float = -1.0, seeding_time_minutes: int = -1
    ) -> bool:
        try:
            await self._call(
                "POST",
                "/api/v2/torrents/setShareLimits",
                data={
                    "hashes": torrent_hash.lower(),
                    "ratioLimit": str(ratio_limit),
                    "seedingTimeLimit": str(seeding_time_minutes),
                    "inactiveSeedingTimeLimit": "-1",
                },
            )
            return True
        except Exception:
            return False


def local_path_exists(path: str | None) -> bool:
    return bool(path and Path(path).exists())
