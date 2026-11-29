"""The absolute number an import names a file by: the library's (upstream's
``absolute_of``) first, the grab's own (``search_ctx.absolute``, recorded by
_grab_numbering) only when the library knows none."""

from __future__ import annotations

import json

from core.video import importer, organization

_TPL = "$series/Season $season/$series - S$seasonE$episode - $absolute"


def _dl(absolute=None):
    ctx = {"scope": "episode", "title": "Black Butler", "season": 2, "episode": 8}
    if absolute is not None:
        ctx["absolute"] = absolute
    return {"kind": "show", "title": "Black Butler", "source": "soulseek",
            "release_title": "Black.Butler.S02E08.1080p.WEB.mkv",
            "size_bytes": 1_000_000_000, "target_dir": "/lib/anime",
            "search_ctx": json.dumps(ctx)}


def _name(dl, absolute_of=None):
    plan = importer.plan_import(dl, "/dl/x/Black.Butler.S02E08.1080p.WEB.mkv",
                                list_dir=lambda d: [],
                                settings=organization.normalize({"episode_template": _TPL}),
                                absolute_of=absolute_of)
    assert plan["action"] == "import"
    return plan["dest"]["filename"]


def test_the_librarys_number_wins_over_the_grabs():
    assert _name(_dl(absolute=99), absolute_of=lambda s, e: 32) == "Black Butler - S02E08 - 032.mkv"


def test_the_grabs_number_is_used_when_the_library_knows_none():
    assert _name(_dl(absolute=32), absolute_of=lambda s, e: None) == "Black Butler - S02E08 - 032.mkv"
    assert _name(_dl(absolute=32)) == "Black Butler - S02E08 - 032.mkv"
