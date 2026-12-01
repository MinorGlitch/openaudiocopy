"""Insertion actions use the ordinary library and offline provider workflows."""

from dataclasses import replace
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLineEdit
from pytestqt.qtbot import QtBot
from support.media import window_for

from openaudiocopy.application.metadata import MetadataService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.playlist import PlaylistSettings
from openaudiocopy.core.models.read_policy import ReadPolicy
from openaudiocopy.devices.virtual import GeneratedPcm, VirtualDrive
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.merge import MergeMode
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.library.query import LibraryQuery, delete_records, search_library
from openaudiocopy.library.repository import Library
from openaudiocopy.metadata.models import LookupResult
from openaudiocopy.ui.models.tracks import Column
from openaudiocopy.ui.workflows import CDInformationDialog
from openaudiocopy.ui.workflows.layout_discovery import LayoutDiscoveryDialog
from openaudiocopy.ui.workflows.metadata import MetadataDialog


def test_insertion_loads_saved_record_without_opening_provider(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    workspace = controller.virtual_workspace
    assert workspace is not None
    library = Library(workspace.library_path)
    saved = replace(
        workspace.record,
        metadata=replace(workspace.record.metadata, title="Saved title"),
    )
    library.save_metadata(saved, CancellationToken())

    try:
        controller.load_drive(workspace.drive, workspace=workspace)
        qtbot.waitUntil(lambda: controller.disc.title == "Saved title")
        assert window.active_dialog is None
        assert not controller.insertion.timer.isActive()
    finally:
        window.close()


@pytest.mark.parametrize("action", ["lookup", "edit", "disabled"])
def test_unknown_virtual_insertion_uses_selected_action(
    qtbot: QtBot, tmp_path: Path, action: str
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    workspace = controller.virtual_workspace
    assert workspace is not None
    library = Library(workspace.library_path)
    delete_records(
        library,
        search_library(library, LibraryQuery(), CancellationToken()).rows,
        CancellationToken(),
    )
    controller.settings.update(
        {
            "general/handle_unknown_cd": action != "disabled",
            "general/unknown_cd_action": "edit" if action == "edit" else "lookup",
            "metadata/provider/name": "musicbrainz",
        }
    )

    try:
        controller.load_drive(workspace.drive, workspace=workspace)
        qtbot.waitUntil(lambda: not controller.insertion.timer.isActive())
        if action == "lookup":
            dialog = window.active_dialog
            assert isinstance(dialog, MetadataDialog)
            qtbot.waitUntil(lambda: not dialog.busy)
            assert dialog.candidates
            assert controller.disc.title == "Virtual audio disc"
        elif action == "edit":
            assert isinstance(window.active_dialog, CDInformationDialog)
        else:
            assert window.active_dialog is None
    finally:
        window.close()


def test_multiple_saved_records_require_review(qtbot: QtBot, tmp_path: Path) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    workspace = controller.virtual_workspace
    assert workspace is not None
    edition = replace(
        workspace.record,
        identifier=str(uuid4()),
        metadata=replace(workspace.record.metadata, title="Another edition"),
    )
    library = Library(workspace.library_path)
    library.commit(library.preview((edition,)), {0: MergeMode.SEPARATE})

    try:
        controller.load_drive(workspace.drive, workspace=workspace)
        qtbot.waitUntil(lambda: window.active_dialog is not None)
        dialog = window.active_dialog
        assert isinstance(dialog, MetadataDialog)
        qtbot.waitUntil(lambda: not dialog.busy)
        assert len(dialog.candidates) == 2
        assert controller.disc.title == "Virtual audio disc"
        assert controller.settings.get("metadata/provider/name") == "musicbrainz"
    finally:
        window.close()


@pytest.mark.parametrize("change", ["edit", "remove", "close", "replacement", "device"])
def test_delayed_library_result_does_not_replace_newer_state(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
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
        # Deliberately emulate a completed operation racing cancellation.
        return lookup(
            service, workspace.drive.layout, current, CancellationToken(), mode=mode
        )

    monkeypatch.setattr(MetadataService, "lookup", delayed)
    try:
        controller.load_drive(workspace.drive, workspace=workspace)
        qtbot.waitUntil(entered.is_set)
        if change == "edit":
            controller.disc.title = "Unsaved edits"
        elif change == "remove":
            controller.media._clear("Removed")
        elif change == "close":
            window.close()
        elif change == "replacement":
            controller.audio_drive = replace(
                workspace.drive,
                layout=replace(workspace.drive.layout, media_id="another-insertion"),
            )
        else:
            controller.audio_drive = replace(
                workspace.drive,
                info=replace(workspace.drive.info, identifier="another-device"),
            )
        release.set()
        qtbot.waitUntil(lambda: not controller.insertion.runner.busy)
        qtbot.waitUntil(lambda: not controller.insertion.timer.isActive())
        assert window.active_dialog is None
        if change == "edit":
            assert controller.disc.title == "Unsaved edits"
        elif change == "remove":
            assert not controller.disc.tracks
        elif change in ("replacement", "device"):
            assert controller.disc.title == "Virtual audio disc"
    finally:
        release.set()
        qtbot.waitUntil(lambda: not controller.insertion.runner.busy)
        window.close()


def test_completion_notification_does_not_run_for_cancel_or_reopened_results(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    beeps: list[bool] = []
    monkeypatch.setattr(
        "openaudiocopy.ui.controller.QApplication.beep", lambda: beeps.append(True)
    )
    controller.settings.update({"general/beep": True})
    try:
        result = JobResult(
            job_id="notification",
            phase=JobPhase.COMPLETED,
            virtual_source=True,
            tracks=(),
            directory=None,
        )
        controller.engine.completed.emit(result)
        controller._extraction_completed(result)
        controller.engine.completed.emit(replace(result, phase=JobPhase.CANCELLED))
        assert beeps == [True]
        controller.settings.update({"general/beep": False})
        controller.engine.completed.emit(result)
        assert beeps == [True]
    finally:
        window.close()


def test_extraction_preferences_become_typed_job_requests(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    controller.settings.update(
        {
            "extraction/skip_errors": True,
            "extraction/limit_duration": True,
            "extraction/duration_multiplier": 7,
            "extraction/cool_drive": True,
            "extraction/cool_interval": 2,
            "extraction/cool_duration": 1,
            "tools/playlist": True,
            "tools/playlist_extended": False,
            "tools/playlist_utf8": True,
        }
    )
    try:
        plan = controller._plan_output(tmp_path / "output")
        assert plan.settings.policy == ReadPolicy(
            skip_errors=True,
            duration_multiplier=7,
            cooling_interval_seconds=120,
            cooling_duration_seconds=60,
        )
        assert plan.playlist == PlaylistSettings(
            enabled=True, extended=False, utf8=True
        )
        controller.settings.update(
            {"extraction/limit_duration": False, "extraction/cool_drive": False}
        )
        plan = controller._plan_output(tmp_path / "output")
        assert plan.settings.policy == ReadPolicy(skip_errors=True)
    finally:
        window.close()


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
