"""Independent integration regressions for the disc-metadata flow."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.application.disc_metadata_provider import DiscMetadataProvider
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.demo.backend import DemoConnection
from openaudiocopy.demo.catalog import ALBUMS, Scenario
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.metadata.selection import changes, select_changes

from .test_cdtext import _block, _response


def test_review_accepts_track_messages_read_from_cd_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    response = _response(
        _block(
            (
                (0x80, 0, 0, b"Album\0One\0"),
                (0x85, 0, 0, b"Album note\0"),
                (0x85, 1, 0, b"Track note\0"),
            ),
            last=6,
        )
    )

    def read_text(self: DemoConnection, cancel: CancellationToken) -> bytes:
        cancel.check()
        return response

    monkeypatch.setattr(DemoConnection, "read_cd_text", read_text)
    workspace = open_workspace(tmp_path, ALBUMS[1], Scenario.CLEAN)
    provider = DiscMetadataProvider(workspace.drive)
    lookup = provider.lookup(
        workspace.drive.layout,
        CancellationToken(),
        mode=FetchMode.OFFLINE,
    )
    candidate = lookup.candidates[0].record
    assert candidate.metadata.comment == "Album note"
    assert ("COMMENT", "Track note") in candidate.tracks[0].tags

    current = workspace.record
    selected = select_changes(current, candidate, changes(current, candidate))
    assert selected.metadata.comment == "Album note"
    assert ("COMMENT", "Track note") in selected.tracks[0].tags


def test_standalone_cue_acquisition_publishes_codes_without_leaving_active_dialog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qtbot: QtBot
) -> None:
    from PySide6.QtWidgets import QFileDialog

    from openaudiocopy.application.layout import discover_drive_layout
    from openaudiocopy.core.cue.parser import parse_cue
    from openaudiocopy.devices.hardware.drive import HardwareDrive
    from openaudiocopy.preferences import Preferences
    from openaudiocopy.ui.main_window import MainWindow

    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    window.controller.load_virtual("quick")
    drive = window.controller.audio_drive
    assert isinstance(drive, HardwareDrive)
    window.controller.audio_drive = drive.with_layout(
        discover_drive_layout(drive, CancellationToken()).layout
    )
    window.controller.settings.update({"tools/cue_codes": True})
    destination = tmp_path / "album.cue"
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda *args, **kwargs: (str(destination), ""),
    )
    window.controller.execute("cue_noncompliant")
    qtbot.waitUntil(lambda: destination.exists() and window.active_dialog is None)
    cue = parse_cue(destination.read_bytes())
    assert ("BARCODE", "5901234123457") in cue.tags
    assert all(
        ("ISRC", f"GBABC26{track.number:05d}") in track.tags for track in cue.tracks
    )
