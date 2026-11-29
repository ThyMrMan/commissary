"""{absolute} in a {Token} template, in a rename (3.7.0): upstream's library rows carry
each episode's absolute number, its rename holds a file whose number isn't known yet,
and its import looks the number up, all only when the template names it. Each of those
checks also sees the brace form ({absolute}, {absolute:000}), not just $absolute."""

from __future__ import annotations

import os

import pytest

from core.commissary import naming
from core.video import organization
from core.video.download_monitor import absolute_lookup
from database.video_database import VideoDatabase
from tests.video.test_absolute_naming import _seed_show

_BRACE_TPL = "{Series Title}/Season {season:00}/{Series Title} - S{season:00}E{episode:00} - {absolute:000}"


@pytest.fixture()
def db(tmp_path):
    d = VideoDatabase(database_path=str(tmp_path / "video_library.db"))
    organization.save(d, {"episode_template": _BRACE_TPL})
    return d


def test_absolute_is_no_longer_import_only():
    assert "absolute" not in naming.LIBRARY_UNAVAILABLE_TOKENS
    assert naming.template_uses_unavailable_tokens(_BRACE_TPL) == []


@pytest.mark.parametrize("tpl, uses", [
    ("{Series Title} - {absolute:000}", True),
    ("{Series Title} - {Absolute}", True),
    ("{Series Title} - S{season:00}E{episode:00}", False),
    ("$series - $absolute", False),       # upstream's own check covers $absolute
])
def test_a_brace_template_naming_it_is_seen(tpl, uses):
    assert naming.template_uses_absolute(tpl) is uses


def test_rows_carry_the_number_for_a_brace_template(db, tmp_path):
    _seed_show(db, tmp_path, files=((1, 1), (2, 8)))
    got = {(r["season_number"], r["episode_number"]): r["absolute_number"]
           for r in db.rename_owned_episode_files()}
    assert got == {(1, 1): 1, (2, 8): 32}


def test_a_brace_template_holds_an_episode_waiting_on_its_number():
    ep = {"season": 2, "episode": 8}
    s = {"episode_template": _BRACE_TPL}
    assert organization.absolute_unknown("episode", dict(ep, absolute=None), s) is True
    assert organization.absolute_unknown("episode", dict(ep, absolute=32), s) is False
    assert organization.absolute_unknown("episode", {"season": 0, "episode": 1}, s) is False


def test_mass_rename_names_by_the_stored_number(db, tmp_path, monkeypatch):
    from api import video as videoapi
    from core.video import mass_rename
    _seed_show(db, tmp_path, files=((2, 8),))
    db.set_setting("tv_path", str(tmp_path / "TV"))
    monkeypatch.setattr(videoapi, "_video_db", db)
    out = mass_rename.preview()
    assert [os.path.basename(e["proposed"]) for e in out["entries"]] == \
        ["Black Butler - S02E08 - 032.mkv"]


def test_mass_rename_holds_an_episode_waiting_on_its_number(db, tmp_path, monkeypatch):
    from api import video as videoapi
    from core.video import mass_rename
    _seed_show(db, tmp_path, files=((2, 8),))
    db.set_setting("tv_path", str(tmp_path / "TV"))
    monkeypatch.setattr(videoapi, "_video_db", db)
    real_rows = db.rename_owned_episode_files
    monkeypatch.setattr(db, "rename_owned_episode_files",
                        lambda: [dict(r, absolute_number=None) for r in real_rows()])
    out = mass_rename.preview()
    assert out["entries"] == [] and out["held"] == 1


def test_an_import_looks_the_number_up_for_a_brace_template(db, tmp_path):
    _seed_show(db, tmp_path)
    look = absolute_lookup(db, {"tmdb_id": 500}, {"episode_template": _BRACE_TPL})
    assert look is not None and look(2, 8) == 32
