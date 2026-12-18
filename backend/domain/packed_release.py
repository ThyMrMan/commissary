"""Detect RAR/archive-only torrent releases so they are refused and blocklisted."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable

from backend.domain.release_parse import is_sample_file, is_video_file

VIDEO = "video"
PACKED = "packed"
UNKNOWN = "unknown"

_ARCHIVE_EXT = frozenset(
    {".rar", ".zip", ".7z", ".tar", ".tgz", ".gz", ".bz2", ".xz", ".arj", ".cab", ".iso", ".img"}
)
_PART_RE = re.compile(r"\.(?:r\d{2,3}|z\d{2,3}|\d{3})$", re.I)
_KIND = {
    ".rar": "rar",
    ".zip": "zip",
    ".7z": "7z",
    ".tar": "tar",
    ".tgz": "tar",
    ".gz": "tar",
    ".bz2": "tar",
    ".xz": "tar",
    ".arj": "arj",
    ".cab": "cab",
    ".iso": "iso",
    ".img": "iso",
}


def _base(name: object) -> str:
    return os.path.basename(str(name or "").replace("\\", "/")).strip().lower()


def is_archive(name: object) -> bool:
    base = _base(name)
    if not base:
        return False
    return os.path.splitext(base)[1] in _ARCHIVE_EXT or bool(_PART_RE.search(base))


def is_playable(name: object) -> bool:
    return is_video_file(name) and not is_sample_file(name)


def archives_in(names: Iterable[object]) -> list[str]:
    return [str(n) for n in (names or []) if is_archive(n)]


def classify(names: Iterable[object]) -> str:
    items = list(names or [])
    if any(is_playable(n) for n in items):
        return VIDEO
    return PACKED if any(is_archive(n) for n in items) else UNKNOWN


def _kinds(packed: list[str]) -> str:
    out: list[str] = []
    for n in packed:
        base = _base(n)
        ext = os.path.splitext(base)[1]
        word = _KIND.get(ext) or (
            "rar"
            if base and _PART_RE.search(base) and base.rsplit(".", 1)[-1][:1] == "r"
            else "split"
        )
        if word not in out:
            out.append(word)
    return "/".join(sorted(out)) or "archive"


def refusal_reason(names: Iterable[object], *, before_finishing: bool = False) -> str:
    packed = archives_in(names)
    if not packed:
        return "No playable video file found in release."
    n = len(packed)
    detail = f"{n} {_kinds(packed)} file{'' if n == 1 else 's'} and nothing playable (e.g. {os.path.basename(packed[0])})"
    if before_finishing:
        return f"Refused before finishing: torrent contains {detail}. Looking for another release."
    return f"Finished with no playable video file — found {detail}."


def list_directory_files(path: str) -> list[str]:
    if not path:
        return []
    if os.path.isfile(path):
        return [path]
    if not os.path.isdir(path):
        return []
    out: list[str] = []
    for dirpath, _dirs, files in os.walk(path):
        out.extend(os.path.join(dirpath, f) for f in files)
    return out
