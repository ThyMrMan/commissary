"""Runtime environment paths and SQLite-backed encrypted settings store."""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.crypto import CryptoBox
from backend.db import Database

SECRET_SETTING_KEYS = frozenset(
    {
        "prowlarr.api_key",
        "qbittorrent.password",
        "plex.token",
        "tmdb.api_key",
        "tvdb.api_key",
    }
)

DEFAULT_SETTINGS: dict[str, Any] = {
    # External services
    "prowlarr.url": "",
    "prowlarr.api_key": "",
    "prowlarr.search_limit": 100,
    "qbittorrent.url": "",
    "qbittorrent.username": "",
    "qbittorrent.password": "",
    "qbittorrent.start_torrents": True,
    "qbittorrent.seed_ratio_goal": 0.0,
    "qbittorrent.seed_time_goal_hours": 0,
    "qbittorrent.seed_remove_data": True,
    "qbittorrent.stall_timeout_minutes": 60,
    "qbittorrent.stall_action": "abandon",  # abandon | pause
    "qbittorrent.min_seeders": 1,
    "qbittorrent.download_paths": ["/downloads"],
    "plex.url": "",
    "plex.token": "",
    "plex.machine_id": "",
    "plex.client_id": "",
    "tmdb.api_key": "",
    "tvdb.api_key": "",
    # Automation / scheduler intervals (minutes; 0 = disabled)
    "schedule.rss_interval_minutes": 15,
    "schedule.wishlist_interval_minutes": 30,
    "schedule.plex_sync_interval_minutes": 360,
    "schedule.show_monitor_interval_minutes": 360,
    "schedule.download_poll_seconds": 10,
    "schedule.settle_seconds": 15,
    # Import & acquisition rules
    "import.mode": "hardlink",  # hardlink | move | copy
    "import.rename_before_import": True,
    "import.min_free_gb": 5.0,
    "acquisition.season_pack_first": True,
    "acquisition.season_pack_preference": "prefer_packs",
    "acquisition.min_pack_episodes": 2,
    "acquisition.season_pack_quiet_days": 14,
    "acquisition.max_grabs_per_run": 10,
    # Auth / security
    "security.session_days": 30,
    "security.allow_plex_signup": True,
    "security.default_auto_approve": False,
    "security.trust_reverse_proxy": False,
}


@dataclass(frozen=True)
class RuntimePaths:
    data_dir: Path
    config_dir: Path
    db_path: Path
    key_path: Path
    host: str
    port: int
    url_base: str

    @classmethod
    def from_env(cls) -> RuntimePaths:
        data_dir = Path(os.environ.get("COMMISSARY_DATA_DIR", "./data")).resolve()
        config_dir = Path(os.environ.get("COMMISSARY_CONFIG_DIR", "./config")).resolve()
        db_path = Path(os.environ.get("COMMISSARY_DB_PATH", str(data_dir / "commissary.db"))).resolve()
        key_path = Path(os.environ.get("COMMISSARY_KEY_PATH", str(config_dir / ".encryption_key"))).resolve()
        host = os.environ.get("COMMISSARY_HOST", "0.0.0.0")
        port = int(os.environ.get("COMMISSARY_PORT", "8080"))
        url_base = os.environ.get("COMMISSARY_URL_BASE", "").strip().rstrip("/")
        return cls(
            data_dir=data_dir,
            config_dir=config_dir,
            db_path=db_path,
            key_path=key_path,
            host=host,
            port=port,
            url_base=url_base,
        )


class SettingsStore:
    """Encrypted SQLite key/value store with typed defaults."""

    def __init__(self, db: Database, crypto: CryptoBox):
        self.db = db
        self.crypto = crypto
        self._ensure_plex_client_id()

    def _ensure_plex_client_id(self) -> None:
        if not self.get("plex.client_id"):
            self.set("plex.client_id", f"commissary-v2-{uuid.uuid4().hex[:16]}")

    def get(self, key: str, default: Any = None) -> Any:
        with self.db.read() as conn:
            row = conn.execute("SELECT value, encrypted FROM settings WHERE key = ?", (key,)).fetchone()
        if row is None:
            if default is not None:
                return default
            return DEFAULT_SETTINGS.get(key)
        raw = row["value"]
        if row["encrypted"]:
            return self.crypto.decrypt(raw)
        try:
            return json.loads(raw)
        except ValueError:
            return raw

    def set(self, key: str, value: Any) -> None:
        is_secret = key in SECRET_SETTING_KEYS
        if is_secret:
            stored = self.crypto.encrypt(str(value or ""))
            enc_flag = 1
        else:
            stored = json.dumps(value)
            enc_flag = 0
        with self.db.write() as conn:
            conn.execute(
                """INSERT INTO settings (key, value, encrypted, updated_at)
                   VALUES (?, ?, ?, datetime('now'))
                   ON CONFLICT(key) DO UPDATE
                   SET value = excluded.value,
                       encrypted = excluded.encrypted,
                       updated_at = datetime('now')""",
                (key, stored, enc_flag),
            )

    def update_many(self, values: dict[str, Any]) -> None:
        for k, v in values.items():
            # Keep existing secret if UI submits redacted placeholder
            if k in SECRET_SETTING_KEYS and v == "__UNCHANGED__":
                continue
            self.set(k, v)

    def get_all(self, *, mask_secrets: bool = True) -> dict[str, Any]:
        merged = dict(DEFAULT_SETTINGS)
        with self.db.read() as conn:
            rows = conn.execute("SELECT key, value, encrypted FROM settings").fetchall()
        for row in rows:
            k = row["key"]
            if row["encrypted"]:
                plain = self.crypto.decrypt(row["value"])
                merged[k] = ("__SET__" if plain else "") if mask_secrets else plain
            else:
                try:
                    merged[k] = json.loads(row["value"])
                except ValueError:
                    merged[k] = row["value"]
        if mask_secrets:
            for sk in SECRET_SETTING_KEYS:
                if merged.get(sk) and merged[sk] != "__SET__":
                    merged[sk] = "__SET__"
        return merged
