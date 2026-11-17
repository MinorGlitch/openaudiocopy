from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLineEdit
from pytestqt.qtbot import QtBot

from openaudiocopy.application.metadata import MetadataService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.devices.virtual import GeneratedPcm, VirtualDrive
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.metadata.models import LookupResult
from openaudiocopy.ui.models.tracks import Column
from openaudiocopy.ui.workflows.layout_discovery import LayoutDiscoveryDialog

from .test_ui import window_for


def test_data_only_insertion_does_not_start_audio_metadata_lookup(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    workspace = controller.virtual_workspace
    assert workspace is not None
    layout = replace(
        workspace.drive.layout,
        tracks=tuple(
            replace(track, kind=TrackKind.DATA)
            for track in workspace.drive.layout.tracks
        ),
    )
    drive = VirtualDrive(layout, GeneratedPcm())

    try:
        controller.load_drive(drive, workspace=workspace)
        assert not controller.disc.tracks
        assert not controller.insertion.timer.isActive()
        assert not controller.insertion.runner.busy
        assert window.active_dialog is None
    finally:
        window.close()


def test_automatic_metadata_does_not_replace_an_uncommitted_track_edit(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    workspace = controller.virtual_workspace
    assert workspace is not None
    entered, release = Event(), Event()
    lookup = MetadataService.lookup

    def delayed(
        service: MetadataService,
        layout: object,
        current: DiscRecord,
        cancel: CancellationToken,
        *,
        mode: FetchMode,
    ) -> LookupResult:
        entered.set()
        assert release.wait(5)
        return lookup(service, workspace.drive.layout, current, cancel, mode=mode)

    monkeypatch.setattr(MetadataService, "lookup", delayed)
    try:
        controller.load_drive(workspace.drive, workspace=workspace)
        qtbot.waitUntil(entered.is_set)
        index = window.model.index(0, Column.TITLE)
        window.table.setCurrentIndex(index)
        window.table.edit(index)
        editor = window.table.findChild(QLineEdit)
        assert editor is not None
        editor.selectAll()
        qtbot.keyClicks(editor, "My unsaved track title")
        initial = controller.disc.tracks[0].title

        release.set()
        qtbot.waitUntil(lambda: not controller.insertion.runner.busy)
        qtbot.wait(250)
        assert controller.disc.tracks[0].title == initial
        qtbot.keyClick(editor, Qt.Key.Key_Return)
        qtbot.waitUntil(
            lambda: controller.disc.tracks[0].title == "My unsaved track title"
        )
    finally:
        release.set()
        qtbot.waitUntil(lambda: not controller.insertion.runner.busy)
        window.close()


@pytest.mark.parametrize("include_indices", [False, True])
@pytest.mark.parametrize("edited", [False, True])
def test_pending_metadata_survives_discovery_without_replacing_edits(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    include_indices: bool,
    edited: bool,
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    workspace = controller.virtual_workspace
    assert workspace is not None
    entered, release = Event(), Event()
    lookup = MetadataService.lookup

    def delayed(
        service: MetadataService,
        layout: object,
        current: DiscRecord,
        cancel: CancellationToken,
        *,
        mode: FetchMode,
    ) -> LookupResult:
        entered.set()
        assert release.wait(10)
        return lookup(service, workspace.drive.layout, current, cancel, mode=mode)

    monkeypatch.setattr(MetadataService, "lookup", delayed)
    try:
        controller.load_drive(workspace.drive, workspace=workspace)
        original = controller.audio_drive
        assert original is not None and not original.layout.gaps_known
        qtbot.waitUntil(entered.is_set)
        controller._detect_gaps(include_indices=include_indices)
        assert isinstance(window.active_dialog, LayoutDiscoveryDialog)
        qtbot.waitUntil(lambda: window.active_dialog is None)

        discovered = controller.audio_drive
        assert discovered is not None and discovered is not original
        assert discovered.layout.media_id == original.layout.media_id
        assert discovered.layout.gaps_known
        if include_indices:
            assert all(track.indices_complete for track in discovered.layout.tracks)
        if edited:
            controller.disc.title = "My unsaved album title"

        # Exercise the insertion check while the library worker is still busy.
        controller.insertion._advance()
        release.set()
        qtbot.waitUntil(lambda: not controller.insertion.runner.busy)
        qtbot.waitUntil(lambda: not controller.insertion.timer.isActive())
        expected = (
            "My unsaved album title" if edited else workspace.record.metadata.title
        )
        assert controller.disc.title == expected
        assert controller.audio_drive is discovered
        assert window.active_dialog is None
    finally:
        release.set()
        qtbot.waitUntil(lambda: not controller.insertion.runner.busy)
        window.close()
