"""Hold a finished torrent import until its files stop changing on disk (settle gate)."""

from __future__ import annotations

import os
from collections.abc import Callable

SETTLE_READS = 2
SETTLE_STATE_CAP = 512


def snapshot_path(path: str) -> tuple[int, int, int] | None:
    """Return (file_count, total_bytes, max_mtime_ns) or None if unreadable/empty."""
    if not path:
        return None
    try:
        if os.path.isfile(path):
            st = os.stat(path)
            return (1, st.st_size, st.st_mtime_ns) if st.st_size > 0 else None
        if not os.path.isdir(path):
            return None
        count = 0
        total = 0
        max_mtime = 0
        for dirpath, _dirs, files in os.walk(path):
            for f in files:
                st = os.stat(os.path.join(dirpath, f))
                count += 1
                total += st.st_size
                if st.st_mtime_ns > max_mtime:
                    max_mtime = st.st_mtime_ns
        return (count, total, max_mtime) if count > 0 and total > 0 else None
    except OSError:
        return None


class SettleTracker:
    """Tracks consecutive identical filesystem snapshots per download key."""

    def __init__(
        self,
        *,
        required_reads: int = SETTLE_READS,
        snapshot_fn: Callable[[str], tuple[int, int, int] | None] = snapshot_path,
    ):
        self.required_reads = max(1, int(required_reads))
        self._snapshot = snapshot_fn
        self._state: dict[str, tuple[str, tuple[int, int, int] | None, int]] = {}

    def has_settled(self, key: str, path: str) -> bool:
        current = self._snapshot(path)
        prior_path, prior_snap, matches = self._state.get(key, ("", None, 0))
        if current is None or current[1] <= 0:
            self._state[key] = (path, None, 0)
            return False
        if path == prior_path and current == prior_snap:
            matches += 1
        else:
            matches = 1
        self._state[key] = (path, current, matches)
        if matches >= self.required_reads:
            self._state.pop(key, None)
            return True
        if len(self._state) > SETTLE_STATE_CAP:
            for stale in list(self._state)[: len(self._state) - SETTLE_STATE_CAP]:
                self._state.pop(stale, None)
        return False

    def forget(self, key: str) -> None:
        self._state.pop(key, None)
