"""The title bar names the version from pyproject.toml and the build day."""

import json
from datetime import date
from importlib.metadata import version
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy import release
from openaudiocopy.core.release import (
    installed_version,
    release_name,
    release_title,
    user_agent,
)


@pytest.mark.parametrize(
    ("number", "name"),
    [
        ("0.1.0b1", "0.1.0beta-1"),
        ("0.2.0a3", "0.2.0alpha-3"),
        ("1.0.0rc2", "1.0.0rc-2"),
        ("1.0.0", "1.0.0"),
        ("1.0.1.post1", "1.0.1.post1"),
    ],
)
def test_release_names_read_like_eac(number: str, name: str) -> None:
    assert release_name(number) == name


def test_a_packaged_build_shows_its_day() -> None:
    title = release_title("OpenAudioCopy", "0.1.0b1", date(2026, 11, 10))

    assert title == "OpenAudioCopy v0.1.0beta-1 10 November 2026"


def test_a_source_checkout_says_it_is_a_development_build() -> None:
    title = release_title("OpenAudioCopy", "0.1.0b1", None)

    assert title == "OpenAudioCopy v0.1.0beta-1 development build"


def test_every_reader_uses_the_installed_version() -> None:
    assert installed_version() == version("openaudiocopy")
    assert user_agent() == f"OpenAudioCopy/{version('openaudiocopy')}"
    assert user_agent("me@example.org").endswith(" (me@example.org)")


def test_the_build_day_comes_from_the_bundled_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "build-info.json"
    record.write_text(json.dumps({"version": "0.1.0b1", "date": "2026-11-10"}))
    monkeypatch.setattr(release, "BUILD_INFO", record)
    release.build_date.cache_clear()

    try:
        assert release.build_date() == date(2026, 11, 10)
        assert release.title().endswith(" 10 November 2026")
    finally:
        release.build_date.cache_clear()


def test_the_main_window_carries_the_release_title(
    qtbot: QtBot, tmp_path: Path
) -> None:
    from openaudiocopy.preferences import Preferences
    from openaudiocopy.ui.main_window import MainWindow

    window = MainWindow(
        settings=Preferences(tmp_path / "current.cfg"),
        library_path=tmp_path / "library.sqlite3",
    )
    qtbot.addWidget(window)

    assert window.windowTitle() == release.title()
    assert window.windowTitle().startswith(
        f"OpenAudioCopy v{release_name(version('openaudiocopy'))} "
    )
