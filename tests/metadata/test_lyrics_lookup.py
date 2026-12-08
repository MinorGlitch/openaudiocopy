"""Database → Get Lyrics From Metadata Provider, searched on LRCLIB."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.core.models.tags import tag_text
from openaudiocopy.core.shortcuts import Platform, current_platform
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.external.lrclib.search import (
    parse_search,
    search_text,
    search_url,
    server_address,
)
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.lyrics import LyricsSearchDialog, stored_lyrics


def test_searches_leave_out_brackets_as_eac_does() -> None:
    assert search_text("  Song (Live) [Remastered 2009]  B-side ") == "Song B-side"
    assert search_url("https://lrclib.net/", "Artist (UK)", "Song (Live)") == (
        "https://lrclib.net/api/search?track_name=Song&artist_name=Artist"
    )


def test_the_server_is_a_plain_web_address() -> None:
    assert server_address(" https://lrclib.example/ ") == "https://lrclib.example"
    for bad in ("ftp://lrclib.net", "lrclib.net", "https://x/?q=1", "https://"):
        with pytest.raises(ValueError, match="lyrics search server"):
            server_address(bad)


def test_answers_prefer_plain_lyrics_and_strip_timed_ones() -> None:
    body = (
        b'[{"trackName": "A", "artistName": "B", "albumName": null,'
        b' "duration": 61.4, "instrumental": false,'
        b' "plainLyrics": "line one\\nline two", "syncedLyrics": "[00:01.00]x"},'
        b' {"trackName": "A", "artistName": "B", "instrumental": false,'
        b' "plainLyrics": null, "syncedLyrics": "[00:01.00] one\\n[01:02.50]two"},'
        b' {"trackName": "C", "artistName": "B", "instrumental": true}]'
    )

    plain, synced, instrumental = parse_search(body)

    assert plain.lyrics == "line one\nline two" and plain.album == ""
    assert plain.duration == 61.4
    assert synced.lyrics == "one\ntwo"
    assert instrumental.instrumental and instrumental.lyrics == ""
    for bad in (b"{}", b"[1]", b'[{"duration": "long"}]', b"not json"):
        with pytest.raises(ValueError, match="LRCLIB"):
            parse_search(bad)


def test_stored_lyrics_keep_one_line_ending_and_eac_s_limit() -> None:
    assert stored_lyrics("a\r\nb\rc\n") == "a\nb\nc"
    assert len(stored_lyrics("x" * 40_000)) == 30_000


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MainWindow:
    def network_forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("The virtual workspace attempted a real HTTP request")

    monkeypatch.setattr(HttpxTransport, "send", network_forbidden)
    widget = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(widget)
    widget.show()
    widget.controller.load_virtual("horizons")
    return widget


def lyrics_window(window: MainWindow, qtbot: QtBot) -> LyricsSearchDialog:
    action = window.menus.actions["get_lyrics"]
    assert action.text() == "Get &Lyrics From Metadata Provider"
    action.trigger()
    dialog = window.active_dialog
    assert isinstance(dialog, LyricsSearchDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    return dialog


def advance(dialog: LyricsSearchDialog, qtbot: QtBot, number: int) -> None:
    while dialog.track.number < number:
        dialog.skip_button.click()
        qtbot.waitUntil(lambda: not dialog.busy)


def lyrics(window: MainWindow, number: int) -> str:
    track = next(t for t in window.controller.disc.tracks if t.number == number)
    return tag_text(track.tags, "LYRICS")


def test_every_track_is_offered_in_turn_in_the_virtual_workspace(
    window: MainWindow, qtbot: QtBot
) -> None:
    dialog = lyrics_window(window, qtbot)

    # The first track is instrumental: accepting no lyrics keeps the track's own.
    assert dialog.windowTitle() == "Get Lyrics · Track 01"
    assert dialog.artist.text() == "The Example Ensemble"
    assert dialog.title_field.text() == "First Light"
    first = dialog.results.topLevelItem(0)
    assert first is not None and first.text(1) == "First Light (instrumental)"
    dialog.accept_button.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.track.number == 2 and not lyrics(window, 1)

    advance(dialog, qtbot, 7)
    assert "street is shining" in dialog.preview.toPlainText()
    dialog.accept_button.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert lyrics(window, 7).startswith("The street is shining")

    # No record for this title; a new search with other words is the way on.
    advance(dialog, qtbot, 9)
    assert "No lyrics were found" in dialog.status.text()
    assert not dialog.accept_button.isEnabled()
    dialog.title_field.setText("Last Train Home")
    dialog.new_search.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert "No bundled response" in dialog.status.text()

    # Two versions: the live one has only timed lyrics, shown without times.
    advance(dialog, qtbot, 12)
    assert dialog.results.topLevelItemCount() == 2
    live = dialog.results.topLevelItem(1)
    assert live is not None
    dialog.results.setCurrentItem(live)
    assert dialog.preview.toPlainText().startswith("Leave the bags")
    assert "[00:" not in dialog.preview.toPlainText()
    with qtbot.waitSignal(dialog.finished):
        dialog.accept_button.click()
    assert lyrics(window, 12) == (
        "Leave the bags beside the door\nThe kettle knows the way"
    )


def test_closing_the_chooser_stops_at_the_current_track(
    window: MainWindow, qtbot: QtBot
) -> None:
    dialog = lyrics_window(window, qtbot)
    advance(dialog, qtbot, 6)

    with qtbot.waitSignal(dialog.finished):
        dialog.reject()

    assert not any(lyrics(window, number) for number in range(1, 13))


def test_alt_y_reaches_get_lyrics_and_copy_cd_keeps_no_key(
    window: MainWindow,
) -> None:
    actions = window.menus.actions
    # macOS moves Alt-letter shortcuts onto ⌥⌘, which Qt writes as Ctrl+Alt.
    expected = "Ctrl+Alt+Y" if current_platform() is Platform.MACOS else "Alt+Y"
    assert actions["get_lyrics"].shortcut().toString() == expected
    assert actions["copy_disc"].shortcut().isEmpty()
