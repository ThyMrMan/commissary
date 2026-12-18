"""Scene, fansub, anime-arc, and daily release name parser & title matcher.

Combines upstream SoulSync's release parsing rules with Commissary's fansub
``[Group] Show - 40``, anime arc numbering (``Bleach - Sennen Kessen Hen - 48``),
and colon-subtitle matching. Pure: no I/O, no DB.
"""

from __future__ import annotations

import os
import re
import unicodedata
from typing import Any

VIDEO_EXTS = frozenset(
    {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".ts", ".m2ts", ".wmv", ".webm", ".flv", ".mpg", ".mpeg"}
)

LEADING_GROUP_TAG = re.compile(r"^\s*\[[^\]]{1,40}\]\s*")
TRAILING_EP_NUM = re.compile(r"[-_]\s*\d{1,4}(?:v\d+)?\s*(?=[\[(]|$)")
_ARC_GLUED_NUM = re.compile(r"[-_\u2013\u2014]\s*0*(\d{1,4})(?:v\d+)?$")

_SUBTITLE_MIN_WORDS = 3
_INSTALLMENT_TAIL = re.compile(
    r"^\s*(?:part|chapter|chap|vol|volume|book|episode|ep|season|series|act|"
    r"the\s+(?:first|second|third|fourth|fifth|final|last))\b",
    re.I,
)
_WANTED_SPELLED_OUT = 3

# Season / episode patterns
_SXE = re.compile(r"(?<![A-Za-z0-9])S(\d{1,2})[\s._-]*E(\d{1,3})(?:[\s._-]*E(\d{1,3}))?(?![0-9])", re.I)
_X_FORMAT = re.compile(r"(?<![A-Za-z0-9])(\d{1,2})x(\d{1,3})(?![0-9])", re.I)
_SEASON_PACK = re.compile(
    r"(?<![A-Za-z0-9])(?:S(\d{1,2})(?:[\s._-]*-[\s._-]*S?(\d{1,2}))?|Seasons?[\s._-]*(\d{1,2})(?:[\s._-]*(?:-|to)[\s._-]*(\d{1,2}))?)(?![\s._-]*E\d)(?![0-9])",
    re.I,
)
_COMPLETE_SERIES = re.compile(r"\b(?:complete[\s._-]*series|seasons?[\s._-]*\d+[\s._-]*(?:-|to)[\s._-]*\d+|S01[\s._-]*-[\s._-]*S?\d{2})\b", re.I)
_AIR_DATE = re.compile(r"(?<!\d)((?:19|20)\d{2})[\s._-](\d{2})[\s._-](\d{2})(?!\d)")
_YEAR_TOKEN = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_YEAR_SUFFIX = re.compile(r"^(.*?\S)[\s.]*\(\s*((?:19|20)\d{2})\s*\)\s*$")
_ABS_E = re.compile(r"(?<![A-Za-z0-9])E(\d{2,4})(?:v\d+)?(?![0-9])", re.I)
_DASH_ABS = re.compile(r"[\s._-]+-\s*0*(\d{1,4})(?:v\d+)?(?:\s*[\[(]|\s*$|\s+\d{3,4}p)", re.I)

_RES_RE = re.compile(r"\b(2160p|4k|uhd|1080p|1080i|720p|576p|480p|sd)\b", re.I)
_DIM_RE = re.compile(r"(?<!\d)(\d{3,4})\s*[xX×]\s*(\d{3,4})(?!\d)")
_SOURCE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Remux", re.compile(r"\bremux\b", re.I)),
    ("Bluray", re.compile(r"\b(?:blu[\s._-]?ray|bdrip|brrip|bdremux|bdmv)\b", re.I)),
    ("WEBDL", re.compile(r"\b(?:web[\s._-]?dl|webdl|amzn|nf|dsnp|atvp|hmax|pcok)\b", re.I)),
    ("WEBRip", re.compile(r"\b(?:web[\s._-]?rip|webrip|\bweb\b)\b", re.I)),
    ("HDTV", re.compile(r"\b(?:hdtv|pdtv|dsr)\b", re.I)),
    ("DVD", re.compile(r"\b(?:dvdrip|dvd[\s._-]?r|dvdr)\b", re.I)),
    ("CAM", re.compile(r"\b(?:cam|hdcam|ts|telesync|tc|telecine|scr|screener|r5)\b", re.I)),
]
_CODEC_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("AV1", re.compile(r"\bav1\b", re.I)),
    ("x265", re.compile(r"\b(?:x265|h[\s._-]?265|hevc)\b", re.I)),
    ("x264", re.compile(r"\b(?:x264|h[\s._-]?264|avc)\b", re.I)),
    ("XviD", re.compile(r"\b(?:xvid|divx)\b", re.I)),
]
_HDR_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("DV HDR10+", re.compile(r"\b(?:dv|dovi|dolby[\s._-]?vision)\b.*\bhdr10\+", re.I)),
    ("DV HDR10", re.compile(r"\b(?:dv|dovi|dolby[\s._-]?vision)\b.*\bhdr(?:10)?\b", re.I)),
    ("DV", re.compile(r"\b(?:dv|dovi|dolby[\s._-]?vision)\b", re.I)),
    ("HDR10+", re.compile(r"\bhdr10\+", re.I)),
    ("HDR10", re.compile(r"\bhdr10\b", re.I)),
    ("HDR", re.compile(r"\bhdr\b", re.I)),
    ("HLG", re.compile(r"\bhlg\b", re.I)),
]
_AUDIO_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("TrueHD Atmos", re.compile(r"\btruehd\b.*\batmos\b|\batmos\b.*\btruehd\b", re.I)),
    ("TrueHD", re.compile(r"\btruehd\b", re.I)),
    ("DTS-HD MA", re.compile(r"\bdts[\s._-]?hd[\s._-]?ma\b", re.I)),
    ("DTS-X", re.compile(r"\bdts[\s._-]?x\b", re.I)),
    ("EAC3 Atmos", re.compile(r"\b(?:ddp|dd\+|eac3|e-ac-3)\b.*\batmos\b", re.I)),
    ("EAC3", re.compile(r"\b(?:ddp|dd\+|eac3|e-ac-3)\b", re.I)),
    ("AC3", re.compile(r"\b(?:dd5\.1|dd2\.0|ac3|ac-3)\b", re.I)),
    ("DTS", re.compile(r"\bdts\b", re.I)),
    ("FLAC", re.compile(r"\bflac\b", re.I)),
    ("AAC", re.compile(r"\baac\b", re.I)),
    ("Opus", re.compile(r"\bopus\b", re.I)),
]
_EDITION_RE = re.compile(
    r"\b(director'?s[\s._-]*cut|extended(?:[\s._-]*edition)?|unrated|theatrical|imax|remastered|final[\s._-]*cut|ultimate[\s._-]*edition|special[\s._-]*edition|collectors?[\s._-]*edition)\b",
    re.I,
)
_GROUP_TAIL_RE = re.compile(r"-([A-Za-z0-9]{2,20})(?:\.[A-Za-z0-9]{2,4})?$")
_META_BOUNDARY = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"S\d{1,2}[\s._-]*E\d{1,3}|S\d{1,2}(?![A-Za-z0-9])|Season[\s._-]*\d+|Complete[\s._-]*Series|"
    r"\d{1,2}x\d{1,3}|(?:19|20)\d{2}[\s._-]\d{2}[\s._-]\d{2}|"
    r"2160p|1080p|1080i|720p|576p|480p|4K|UHD|"
    r"WEB[\s._-]?DL|WEBDL|WEB[\s._-]?Rip|Blu[\s._-]?Ray|BDRip|BRRip|Remux|HDTV|DVDRip|"
    r"x264|x265|H[\s._-]?264|H[\s._-]?265|HEVC|AV1|REPACK|PROPER|MULTI|DUAL[\s._-]?AUDIO"
    r")(?![A-Za-z0-9])",
    re.I,
)
_EXTRA_OK_WORDS = frozenset(
    {
        "extended", "unrated", "remastered", "imax", "theatrical", "uncut", "uncensored",
        "repack", "proper", "internal", "hybrid", "directors", "director", "cut", "edition",
        "special", "final", "ultimate", "collectors", "collector", "complete", "collection",
        "multi", "dual", "audio", "dubbed", "subbed", "eng", "english", "jpn", "japanese",
        "us", "uk", "au", "ca", "nz",
    }
)
_LIBRARY_FOLDER_NAMES = frozenset(
    {"extras", "bonus", "featurettes", "specials", "trailers", "shorts", "deleted scenes", "scenes"}
)
_NAME_BEFORE_EPISODE = re.compile(r"^.+?[\s._-]+(?:S\d{1,2}[\s._-]*E\d{1,3}|\d{1,2}x\d{1,3})", re.I)


def is_video_file(path: Any) -> bool:
    ext = os.path.splitext(str(path or ""))[1].lower()
    return ext in VIDEO_EXTS


def is_sample_file(path: Any) -> bool:
    base = os.path.basename(str(path or "").replace("\\", "/")).lower()
    return "sample" in base or base.startswith("rarbg.com")


def _spaces(text: str) -> str:
    return re.sub(r"[\s._]+", " ", text).strip()


def normalize_title(text: Any) -> str:
    s = unicodedata.normalize("NFKD", str(text or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.lower().replace("&", " and ")
    s = re.sub(r"['\u2019`]", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    # Fold leading articles for loose comparison
    for art in ("the ", "a ", "an "):
        if s.startswith(art) and len(s) > len(art) + 1:
            s = s[len(art) :]
            break
    return s


def title_region(release_name: Any) -> str:
    """Title portion of a release name as written, separators intact."""
    t = str(release_name or "").strip()
    if not t:
        return ""
    cut = None
    years = list(_YEAR_TOKEN.finditer(t))
    if years and _spaces(t[: years[-1].start()]):
        cut = years[-1].start()
    m = _META_BOUNDARY.search(t)
    if m and _spaces(t[: m.start()]) and (cut is None or m.start() < cut):
        cut = m.start()
    return t[: len(t) if cut is None else cut]


def extract_title(release_name: Any) -> str:
    raw = str(release_name or "").strip()
    if not raw:
        return ""
    stem = os.path.splitext(raw)[0] if is_video_file(raw) else raw
    reg = title_region(stem)
    cleaned = _spaces(reg).strip(" -_([")
    return cleaned


def _release_title_year(release_name: Any) -> int | None:
    s = str(release_name or "")
    years = [int(m.group(1)) for m in _YEAR_TOKEN.finditer(s) if 1900 <= int(m.group(1)) <= 2099]
    return years[-1] if years else None


def acceptable_titles(want_title: Any) -> list[str]:
    if isinstance(want_title, str):
        items = [want_title]
    else:
        items = list(want_title or [])
    out: list[str] = []
    for item in items:
        n = normalize_title(item)
        if n and n not in out:
            out.append(n)
    return out


def _year_qualified_wants(want_title: Any) -> list[tuple[str, int]]:
    items = [want_title] if isinstance(want_title, str) else list(want_title or [])
    out: list[tuple[str, int]] = []
    for item in items:
        m = _YEAR_SUFFIX.match(str(item or "").strip())
        if m:
            base = normalize_title(m.group(1))
            if base:
                out.append((base, int(m.group(2))))
    return out


def fansub_candidates(cands: list[str]) -> list[str]:
    out: list[str] = []
    for c in cands:
        tagless = LEADING_GROUP_TAG.sub("", c, count=1)
        if tagless != c:
            for extra in (tagless, TRAILING_EP_NUM.sub("", tagless)):
                if extra not in cands and extra not in out:
                    out.append(extra)
    return out


def title_variants(raw_title: Any, normalized: str) -> list[str]:
    out = [normalized]
    raw = str(raw_title or "")
    if ":" not in raw:
        return out
    parts = raw.split(":")
    for i in range(1, len(parts)):
        head = normalize_title(":".join(parts[:i]))
        tail = ":".join(parts[i:])
        if (
            head
            and head not in out
            and len(head.split()) >= _SUBTITLE_MIN_WORDS
            and not _INSTALLMENT_TAIL.match(tail)
        ):
            out.append(head)
    return out


def fansub_absolute_episode(release_name: Any) -> int | None:
    t = str(release_name or "")
    tagless = LEADING_GROUP_TAG.sub("", t, count=1)
    if tagless == t:
        return None
    m = TRAILING_EP_NUM.search(tagless)
    digits = "".join(ch for ch in m.group(0) if ch.isdigit()) if m else ""
    return int(digits) if digits else None


def has_absolute_episode(release_name: Any, want_absolute: int) -> bool:
    try:
        want = int(want_absolute)
    except (TypeError, ValueError):
        return False
    if want <= 0:
        return False
    s = str(release_name or "")
    fa = fansub_absolute_episode(s)
    if fa is not None and fa == want:
        return True
    for pat in (_ABS_E, _DASH_ABS):
        for m in pat.finditer(s):
            if int(m.group(1)) == want:
                return True
    return False


def arc_episode_number(release_name: Any, want_title: Any) -> int | None:
    wants = acceptable_titles(want_title)
    if not wants:
        return None
    raw = str(release_name or "")
    cands = [raw]
    tagless = LEADING_GROUP_TAG.sub("", raw, count=1)
    if tagless != raw:
        cands.append(tagless)
    for cand in cands:
        head = title_region(cand).strip().rstrip(" ([{")
        m = _ARC_GLUED_NUM.search(head)
        if not m:
            continue
        name = normalize_title(head[: m.start()])
        if any(name != w and name.startswith(w + " ") for w in wants):
            return int(m.group(1))
    return None


def arc_episode_match(release_name: Any, want_title: Any, want_episode: Any) -> bool:
    try:
        want = int(want_episode)
    except (TypeError, ValueError):
        return False
    n = arc_episode_number(release_name, want_title)
    return n is not None and n == want


def compared_title(release_name: Any) -> str:
    text = extract_title(LEADING_GROUP_TAG.sub("", str(release_name or ""), count=1))
    return re.sub(r"\s+", " ", re.sub(r"[\[\]()]+", " ", text)).strip()


def wanted_text(want_title: Any) -> str:
    if isinstance(want_title, str):
        return want_title
    names = [str(t) for t in (want_title or []) if t]
    if not names:
        return "?"
    if len(names) <= _WANTED_SPELLED_OUT:
        return " / ".join(names)
    return f"{' / '.join(names[:_WANTED_SPELLED_OUT])} (+{len(names) - _WANTED_SPELLED_OUT} more)"


def _anime_title(cand: str) -> str:
    t = LEADING_GROUP_TAG.sub("", cand, count=1)
    m = _DASH_ABS.search(t)
    if m:
        return normalize_title(t[: m.start()])
    return ""


def titles_match(release_name: Any, want_title: Any, want_year: Any = None) -> bool:
    wants = acceptable_titles(want_title)
    if not wants:
        return True
    year_wants = _year_qualified_wants(want_title)
    raw = str(release_name or "")
    cands = [raw]
    segs = [s for s in re.split(r"[\\/]+", raw) if s.strip()]
    if len(segs) > 1:
        cands += segs
    file_idx = len(cands) - 1
    cands += fansub_candidates(cands)

    def matches(cand: str, got: str) -> bool:
        anime = _anime_title(cand)
        if anime and anime in wants:
            return True
        if year_wants:
            rel_year = _release_title_year(cand)
            if rel_year and any(got == base and abs(rel_year - y) <= 1 for base, y in year_wants):
                return True
        raw_ext = extract_title(cand)
        for variant in title_variants(raw_ext, got):
            for want in wants:
                if variant == want or variant.replace(" ", "") == want.replace(" ", ""):
                    return True
                if variant.startswith(want + " "):
                    extra = variant[len(want) :].split()
                    if all(w in _EXTRA_OK_WORDS for w in extra):
                        return True
        return False

    stem = os.path.splitext(segs[-1])[0] if len(segs) > 1 else ""
    file_got = normalize_title(extract_title(stem)) if _NAME_BEFORE_EPISODE.match(stem) else ""
    file_names_other = bool(file_got) and not matches(segs[-1], file_got)

    for i, cand in enumerate(cands):
        got = normalize_title(extract_title(cand))
        if not got:
            continue
        is_parent_folder = 0 < i < file_idx
        if is_parent_folder and file_names_other and got in _LIBRARY_FOLDER_NAMES:
            continue
        if matches(cand, got):
            return True
    return False


def parse_release(name: Any) -> dict[str, Any]:
    """Parse a release title or filename into structured metadata."""
    raw = str(name or "").strip()
    base = os.path.basename(raw.replace("\\", "/"))
    stem = os.path.splitext(base)[0] if is_video_file(base) else base

    # Resolution (explicit tag or WxH dimensions like 720x480 / 1920x1080)
    res = None
    rm = _RES_RE.search(stem)
    if rm:
        val = rm.group(1).lower()
        res = "2160p" if val in ("4k", "uhd", "2160p") else ("1080p" if val == "1080i" else val)
    else:
        dm = _DIM_RE.search(stem)
        if dm:
            w, h = int(dm.group(1)), int(dm.group(2))
            if w >= 3200 or h >= 2000:
                res = "2160p"
            elif w >= 1800 or h >= 1000:
                res = "1080p"
            elif w >= 1200 or h >= 700:
                res = "720p"
            elif w >= 500 or h >= 400:
                res = "480p"

    # Source
    source = None
    for label, pat in _SOURCE_PATTERNS:
        if pat.search(stem):
            source = label
            break

    # Codec, HDR, Audio, Edition
    video_codec = next((lbl for lbl, pat in _CODEC_PATTERNS if pat.search(stem)), None)
    hdr = next((lbl for lbl, pat in _HDR_PATTERNS if pat.search(stem)), None)
    audio = next((lbl for lbl, pat in _AUDIO_PATTERNS if pat.search(stem)), None)
    em = _EDITION_RE.search(stem)
    edition = re.sub(r"[._]+", " ", em.group(1)).strip() if em else None

    # Release group: [FansubGroup] prefix OR trailing -Group
    group = None
    lg = re.match(r"^\s*\[([^\]]{1,40})\]", stem)
    if lg:
        group = lg.group(1).strip()
    else:
        tg = _GROUP_TAIL_RE.search(stem)
        if tg:
            cand_grp = tg.group(1)
            if cand_grp.lower() not in {"dl", "rip", "ma", "hd", "hdr", "x264", "x265", "hevc", "av1", "atmos"}:
                group = cand_grp

    # Season / Episode / Pack / Air Date / Absolute
    season: int | None = None
    season_end: int | None = None
    episode: int | None = None
    episode_end: int | None = None
    air_date: str | None = None
    absolute: int | None = None
    is_season_pack = False
    is_series_pack = bool(_COMPLETE_SERIES.search(stem))

    sxe = _SXE.search(stem)
    if sxe:
        season = int(sxe.group(1))
        episode = int(sxe.group(2))
        if sxe.group(3):
            episode_end = int(sxe.group(3))
    else:
        xf = _X_FORMAT.search(stem)
        if xf:
            season = int(xf.group(1))
            episode = int(xf.group(2))
        else:
            dm = _AIR_DATE.search(stem)
            if dm:
                air_date = f"{dm.group(1)}-{dm.group(2)}-{dm.group(3)}"
            sp = _SEASON_PACK.search(stem)
            if sp:
                season = int(sp.group(1) or sp.group(3))
                is_season_pack = True
                end_raw = sp.group(2) or sp.group(4)
                if end_raw:
                    season_end = int(end_raw)
                    if season_end > season:
                        is_series_pack = True
            else:
                absolute = fansub_absolute_episode(stem)
                if absolute is None:
                    am = _ABS_E.search(stem)
                    if am:
                        absolute = int(am.group(1))

    year = _release_title_year(stem) if not air_date else int(air_date[:4])
    proper = bool(re.search(r"\b(?:proper|repack|rerip)\b", stem, re.I))

    return {
        "title": raw,
        "clean_title": extract_title(stem),
        "year": year,
        "season": season,
        "season_end": season_end,
        "episode": episode,
        "episode_end": episode_end,
        "absolute": absolute,
        "air_date": air_date,
        "is_season_pack": is_season_pack,
        "is_series_pack": is_series_pack,
        "resolution": res,
        "source": source,
        "video_codec": video_codec,
        "hdr": hdr,
        "audio": audio,
        "edition": edition,
        "release_group": group,
        "proper": proper,
    }
