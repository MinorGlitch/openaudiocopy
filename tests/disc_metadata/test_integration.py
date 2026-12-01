"""Disc identifiers reach published CUEs and codec tags through the shared job."""

from dataclasses import replace
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.cdtext import cdtext_block, cdtext_response
from support.extraction_jobs import run_extraction

from openaudiocopy.application.disc_metadata_provider import DiscMetadataProvider
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.application.metadata import MetadataService
from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.parser import parse_cue
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.encoding import FlacSettings, Mp3Settings, OutputPreset
from openaudiocopy.core.models.output import CueMetadataSettings
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.demo.backend import DemoConnection
from openaudiocopy.demo.catalog import ALBUMS, Scenario
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.model import AlbumMetadata
from openaudiocopy.library.repository import Library
from openaudiocopy.metadata.selection import changes, select_changes


@pytest.mark.parametrize("codec", ["wav", "flac", "mp3"])
def test_codes_are_prepared_before_output_and_encoding(
    tmp_path: Path, codec: str
) -> None:
    workspace = open_workspace(tmp_path / "demo", ALBUMS[1], Scenario.CLEAN)
    token = CancellationToken()
    drive = workspace.drive.with_layout(
        discover_drive_layout(workspace.drive, token).layout
    )
    output = tmp_path / "output"
    output.mkdir()
    encodings = ()
    if codec != "wav":
        settings = FlacSettings() if codec == "flac" else Mp3Settings()
        encodings = (OutputPreset(identifier=codec, name=codec, settings=settings),)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        output,
        ExtractionSettings(use_accuraterip=False, use_ctdb=False),
        create_cue=True,
        cue_metadata=CueMetadataSettings(read_codes=True),
        encodings=encodings,
        keep_wave=codec == "wav",
    )
    prepared: list[ExtractionPlan] = []
    result = run_extraction(
        plan,
        drive,
        token,
        lambda _: None,
        provider=None,
        mode=FetchMode.OFFLINE,
        prepared=prepared.append,
    )
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert len(prepared) == 1 and prepared[0].job_id == plan.job_id
    assert prepared[0].tracks[0].tags == (("ISRC", "GBABC2600001"),)
    assert ("BARCODE", "5901234123457") in prepared[0].tags.values
    cues = list(output.rglob("*.cue"))
    assert len(cues) == 1
    cue = parse_cue(cues[0].read_bytes())
    assert ("BARCODE", "5901234123457") in cue.tags
    assert ("ISRC", "GBABC2600001") in cue.tracks[0].tags
    files = list(output.rglob(f"*.{codec}"))
    assert len(files) == 1
    if codec != "wav":
        metadata = read_file_metadata(files[0])
        assert ("ISRC", "GBABC2600001") in metadata.tags.values
        assert ("BARCODE", "5901234123457") in metadata.tags.values


def test_media_change_during_code_preparation_fails_before_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = open_workspace(tmp_path / "demo", ALBUMS[1], Scenario.CLEAN)
    token = CancellationToken()
    drive = workspace.drive.with_layout(
        discover_drive_layout(workspace.drive, token).layout
    )
    output = tmp_path / "output"
    output.mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        output,
        create_cue=True,
        cue_metadata=CueMetadataSettings(read_codes=True),
    )

    def changed(self: DemoConnection, cancel: CancellationToken) -> str | None:
        raise DeviceError(DeviceErrorCode.MEDIA_CHANGED, "Disc changed")

    monkeypatch.setattr(DemoConnection, "read_catalog", changed)
    result = run_extraction(
        plan, drive, token, lambda _: None, provider=None, mode=FetchMode.OFFLINE
    )
    assert result.phase == JobPhase.FAILED
    assert result.failure is not None and result.failure.code == "media_changed"
    assert not list(output.rglob("*.wav"))
    assert not list(output.rglob("*.cue"))


def test_review_accepts_track_messages_read_from_cd_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    response = cdtext_response(
        cdtext_block(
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


def test_identifiers_require_review_and_preserve_unrelated_repeated_tags(
    tmp_path: Path,
) -> None:
    workspace = open_workspace(tmp_path, ALBUMS[1], Scenario.CLEAN)
    service = MetadataService(
        workspace.library_path, DiscMetadataProvider(workspace.drive)
    )
    candidate = (
        service.lookup(
            workspace.drive.layout,
            workspace.record,
            CancellationToken(),
            mode=FetchMode.OFFLINE,
        )
        .candidates[0]
        .record
    )
    existing = replace(
        candidate,
        metadata=AlbumMetadata(title="My title", upc="1234567890123"),
        tags=(("COMMENT", "One"), ("COMMENT", "Two"), ("BARCODE", "1234567890123")),
        tracks=tuple(
            replace(t, tags=(("ISRC", "USABC2600001"),)) for t in candidate.tracks
        ),
    )
    proposed = changes(existing, candidate)
    title_only = select_changes(
        existing, candidate, tuple(c for c in proposed if c.field == "title")
    )
    assert title_only.metadata.upc == existing.metadata.upc
    assert all(t.tags == (("ISRC", "USABC2600001"),) for t in title_only.tracks)
    accepted = select_changes(existing, candidate, proposed)
    assert accepted.metadata.upc == "5901234123457"
    assert ("ISRC", "GBABC2600001") in accepted.tracks[0].tags
    assert [(k, v) for k, v in accepted.tags if k == "COMMENT"] == [
        ("COMMENT", "One"),
        ("COMMENT", "Two"),
    ]
    saved = service.save(accepted, CancellationToken())
    assert (
        Library(workspace.library_path).get(saved.identifier).content_hash
        == accepted.content_hash
    )


def test_multiple_songwriters_remain_separate_after_review(tmp_path: Path) -> None:
    workspace = open_workspace(tmp_path, ALBUMS[1], Scenario.CLEAN)
    current = workspace.record
    candidate = replace(
        current,
        tracks=tuple(
            replace(t, tags=(("LYRICIST", "One"), ("LYRICIST", "Two")))
            for t in current.tracks
        ),
    )
    accepted = select_changes(current, candidate, changes(current, candidate))
    assert tuple(p for p in accepted.tracks[0].tags if p[0] == "LYRICIST") == (
        ("LYRICIST", "One"),
        ("LYRICIST", "Two"),
    )
