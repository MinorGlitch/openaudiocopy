"""Potentially long container inspection runs on the cancellable playback worker."""

from pathlib import Path
from threading import Event, get_ident

import pytest
from playback.test_playback import player, region
from pytestqt.qtbot import QtBot

from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.playback.audition import Audition
from openaudiocopy.ui.workflows.audition import AuditionDialog


def test_stop_cancels_background_file_inspection(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ui_thread = get_ident()
    entered = Event()

    def inspect(
        cls: type[FileSource], path: Path, cancel: CancellationToken | None = None
    ) -> FileSource:
        assert get_ident() != ui_thread
        assert cancel is not None
        entered.set()
        cancel.wait(5)
        raise AssertionError("Stop did not cancel file inspection")

    monkeypatch.setattr(FileSource, "inspect", classmethod(inspect))
    audition = Audition(1, tmp_path / "long.mp3", region(0, 44100), ())
    with player(qtbot) as (service, _):
        dialog = AuditionDialog((audition,), service)
        qtbot.addWidget(dialog)
        item = dialog.positions.topLevelItem(0)
        assert item is not None
        dialog.positions.setCurrentItem(item)
        dialog.play()
        qtbot.waitUntil(entered.is_set)
        service.stop()
        qtbot.waitUntil(lambda: not service.busy, timeout=2000)
        assert not dialog.message.text()
