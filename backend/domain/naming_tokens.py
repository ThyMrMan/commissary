"""Sonarr/Radarr-style ``{Token}`` naming grammar (ported from Commissary).

Supports:
  * Conditional ``{...}`` groups that disappear entirely when the inner token is empty
    (e.g. ``{[Quality Full]}`` or ``{-Release Group}``).
  * Nested groups (e.g. ``{edition-{Edition Tags}}``).
  * ``:spec`` formatting: zero-padding for numeric tokens (``{Season:00}``) and
    character caps for text tokens (``{Episode CleanTitle:90}``).
  * Case- and space-insensitive token lookup (while keeping hyphens significant
    for ``{Air-Date}`` vs ``{AirDate}``).
  * ``strip_orphan_brackets`` for split-bracket idioms like ``{[A}{ B]}``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from typing import Any

_SPEC = re.compile(r"^(?P<name>.*?)(?::(?P<spec>[^:]*))?$", re.S)
_CLEAN_DROP = re.compile(r"[\\/:*?\"<>|]+")
_CLEAN_SMART = str.maketrans({"\u2019": "", "'": "", "\u2018": "", "\u201c": "", "\u201d": ""})
_ARTICLES = ("The ", "A ", "An ")


def canonical(name: Any) -> str:
    """Fold a token name for lookup: lowercase, spaces/underscores removed, hyphens kept."""
    return re.sub(r"[^a-z0-9-]+", "", str(name or "").lower())


def clean_title(value: Any) -> str:
    """Sonarr/Radarr CleanTitle: strip filename-hostile chars and apostrophes."""
    s = str(value or "").translate(_CLEAN_SMART)
    s = _CLEAN_DROP.sub("", s)
    return re.sub(r"\s+", " ", s).strip()


def title_the(value: Any) -> str:
    """'The Matrix' -> 'Matrix, The'."""
    s = str(value or "").strip()
    for art in _ARTICLES:
        if s.startswith(art):
            return f"{s[len(art):].strip()}, {art.strip()}"
    return s


def strip_orphan_brackets(text: str) -> str:
    """Drop brackets left unpaired by a conditional group that rendered empty."""
    out: list[str] = []
    depth = 0
    for ch in str(text or ""):
        if ch == "[":
            depth += 1
            out.append(ch)
        elif ch == "]":
            if depth <= 0:
                continue
            depth -= 1
            out.append(ch)
        else:
            out.append(ch)
    if depth <= 0:
        return "".join(out)
    result = "".join(out)
    for _ in range(depth):
        idx = result.rfind("[")
        if idx < 0:
            break
        result = result[:idx] + result[idx + 1 :]
    return result


def _apply_spec(raw: str, spec: str | None, numeric: bool) -> str:
    if not spec:
        return raw
    spec = spec.strip()
    if not spec.isdigit():
        return raw
    if numeric:
        try:
            return f"{int(raw):0{len(spec)}d}"
        except (TypeError, ValueError):
            return raw
    limit = int(spec)
    return raw[:limit].rstrip() if limit > 0 and len(raw) > limit else raw


class TokenSet:
    """Resolved token vocabulary: canonical name -> (value, is_numeric)."""

    def __init__(self, values: dict[str, Any], numeric: Iterable[str] = ()):
        self._numeric = {canonical(n) for n in numeric}
        self._values: dict[str, str] = {}
        for name, value in (values or {}).items():
            key = canonical(name)
            self._values[key] = "" if value is None else str(value)
        self._ordered = sorted(self._values, key=len, reverse=True)

    def names(self) -> list[str]:
        return list(self._values)

    def match(self, body: str) -> tuple[str, str, str] | None:
        m = _SPEC.match(body or "")
        head, spec = (m.group("name") or ""), m.group("spec")
        folded = canonical(head)
        for key in self._ordered:
            idx = folded.find(key)
            if idx < 0:
                continue
            start = end = None
            kept = 0
            for pos, ch in enumerate(head):
                if canonical(ch):
                    if kept == idx and start is None:
                        start = pos
                    kept += 1
                    if kept == idx + len(key):
                        end = pos + 1
                        break
            if start is None or end is None:
                continue
            raw = _apply_spec(self._values[key], spec, key in self._numeric)
            return head[:start], raw, head[end:]
        return None


def _render(
    text: str, tokens: TokenSet, sanitize: Callable[[str], str] | None
) -> tuple[str, bool]:
    out: list[str] = []
    i = 0
    produced = False
    while True:
        start = text.find("{", i)
        if start < 0:
            out.append(text[i:])
            break
        depth, j = 1, start + 1
        while j < len(text) and depth:
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
            j += 1
        if depth:
            out.append(text[i:])
            break
        out.append(text[i:start])
        body = text[start + 1 : j - 1]
        if "{" in body:
            inner, inner_produced = _render(body, tokens, sanitize)
            if inner_produced:
                out.append(inner)
                produced = True
            i = j
            continue
        hit = None if "$" in body else tokens.match(body)
        if hit is None and "$" in body:
            out.append("{" + body + "}")
        elif hit is None:
            out.append(body)
        else:
            prefix, value, suffix = hit
            if value:
                out.append(prefix + (sanitize(value) if sanitize else value) + suffix)
                produced = True
        i = j
    return "".join(out), produced


def render(
    template: Any, tokens: TokenSet, *, sanitize: Callable[[str], str] | None = None
) -> str:
    return _render(str(template or ""), tokens, sanitize)[0]


def has_brace_tokens(template: Any) -> bool:
    return "{" in str(template or "")
