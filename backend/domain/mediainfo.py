"""Lightweight ffprobe CLI wrapper for resolution, codecs, HDR, audio, and duration."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable
from typing import Any


def resolution_from_dimensions(width: int | None, height: int | None) -> str | None:
    w, h = int(width or 0), int(height or 0)
    if w >= 3600 or h >= 2000:
        return "2160p"
    if w >= 1800 or h >= 1000:
        return "1080p"
    if w >= 1200 or h >= 680:
        return "720p"
    if w > 0 or h > 0:
        return "480p"
    return None


def _norm_video_codec(name: str | None) -> str | None:
    n = (name or "").lower()
    if n in ("hevc", "h265"):
        return "x265"
    if n in ("h264", "avc"):
        return "x264"
    if n == "av1":
        return "AV1"
    if n in ("mpeg2video", "mpeg4"):
        return n.upper()
    return name or None


def _norm_audio_codec(name: str | None, profile: str | None = None) -> str | None:
    n = (name or "").lower()
    p = (profile or "").lower()
    if n == "truehd":
        return "TrueHD Atmos" if "atmos" in p else "TrueHD"
    if n == "eac3":
        return "EAC3 Atmos" if "atmos" in p else "EAC3"
    if n == "ac3":
        return "AC3"
    if n == "dts":
        if "ma" in p:
            return "DTS-HD MA"
        if "dts:x" in p or "dtsx" in p:
            return "DTS-X"
        return "DTS"
    if n in ("aac", "flac", "opus"):
        return n.upper() if n != "opus" else "Opus"
    return name or None


def _channels_label(channels: int | None) -> str | None:
    c = int(channels or 0)
    return {1: "1.0", 2: "2.0", 6: "5.1", 8: "7.1"}.get(c, f"{c}.0" if c > 0 else None)


def _dynamic_range(video: dict[str, Any]) -> str | None:
    side_data = video.get("side_data_list") or []
    has_dv = any("dovi" in str(sd.get("side_data_type") or "").lower() for sd in side_data)
    has_hdr10p = any("hdr10+" in str(sd.get("side_data_type") or "").lower() for sd in side_data)
    transfer = str(video.get("color_transfer") or "").lower()
    has_hdr10 = transfer == "smpte2084"
    has_hlg = transfer == "arib-std-b67"
    if has_dv and has_hdr10p:
        return "DV HDR10+"
    if has_dv and has_hdr10:
        return "DV HDR10"
    if has_dv:
        return "DV"
    if has_hdr10p:
        return "HDR10+"
    if has_hdr10:
        return "HDR10"
    if has_hlg:
        return "HLG"
    return None


def parse_ffprobe(data: dict[str, Any]) -> dict[str, Any]:
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    subs = [s for s in streams if s.get("codec_type") == "subtitle"]

    audio_langs = sorted(
        {
            str((s.get("tags") or {}).get("language") or "").lower()
            for s in audios
            if (s.get("tags") or {}).get("language")
        }
    )
    sub_langs = sorted(
        {
            str((s.get("tags") or {}).get("language") or "").lower()
            for s in subs
            if (s.get("tags") or {}).get("language")
        }
    )

    try:
        duration_sec = float(fmt.get("duration") or 0)
    except (TypeError, ValueError):
        duration_sec = 0.0

    primary_audio = audios[0] if audios else {}
    return {
        "width": int(video.get("width") or 0) if video else 0,
        "height": int(video.get("height") or 0) if video else 0,
        "resolution": resolution_from_dimensions(video.get("width"), video.get("height")) if video else None,
        "video_codec": _norm_video_codec(video.get("codec_name")) if video else None,
        "dynamic_range": _dynamic_range(video) if video else None,
        "audio_codec": _norm_audio_codec(primary_audio.get("codec_name"), primary_audio.get("profile")),
        "audio_channels": _channels_label(primary_audio.get("channels")),
        "audio_languages": audio_langs,
        "subtitle_languages": sub_langs,
        "duration_sec": duration_sec,
    }


def ffprobe_available() -> bool:
    return shutil.which("ffprobe") is not None


def probe_file(path: str, *, runner: Callable[[str], str | None] | None = None) -> dict[str, Any] | None:
    if runner is not None:
        raw = runner(path)
    else:
        exe = shutil.which("ffprobe")
        if not exe:
            return None
        try:
            proc = subprocess.run(
                [exe, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", path],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            raw = proc.stdout if proc.returncode == 0 else None
        except Exception:
            return None
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return parse_ffprobe(data) if isinstance(data, dict) else None
    except ValueError:
        return None
