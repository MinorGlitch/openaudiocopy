"""A data track after the audio whose pregap the drive gives no position for."""

import wave
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.layout.requirements import (
    unresolved_audio_layout,
    without_undetermined_gaps,
)
from openaudiocopy.core.layout.settings import GapMethod, GapSettings
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.backend import DemoConnection
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import DemoWorkspace, open_workspace
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.interfaces import AudioTransfer
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.manifest import manifest_document
from openaudiocopy.outputs.report import result_text
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow

ALBUM = album_by_key("quick")
LAST_AUDIO = ALBUM.layout.tracks[-1]

# Authored geometry of the scenario, written out so that nothing here is
# derived from what the reader measured. The data track begins at the album's
# lead-out. Its pregap takes the last 225 sectors of the sixth track: 75
# recorded as audio, then 150 recorded as data.
DATA_START = 6825
PREGAP_START = 6600
DATA_CODED_START = 6675

FACT = "Track 06: the pregap of data track 07, which follows it, could not be measured."
ASSUMPTION_START = (
    "Track 06: assumed to end at sector 6674, 150 sectors before data track 07."
)


@pytest.fixture(autouse=True)
def fast_offline_virtual_drive(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("The virtual workspace attempted a live request")

    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    monkeypatch.setattr(HttpxTransport, "send", forbidden)


def _workspace(root: Path) -> DemoWorkspace:
    return open_workspace(root, ALBUM, Scenario.DATA_PREGAP_UNREADABLE)


def _assumed_layout(workspace: DemoWorkspace) -> DiscLayout:
    detected = discover_drive_layout(
        workspace.drive, CancellationToken(), settings=GapSettings(GapMethod.A)
    ).layout
    return without_undetermined_gaps(
        detected, unresolved_audio_layout(detected, include_indices=True)
    )


def test_the_disc_has_the_albums_audio_and_a_data_track_in_the_same_session(
    tmp_path: Path,
) -> None:
    workspace = _workspace(tmp_path)

    layout = workspace.drive.layout

    assert (ALBUM.layout.lead_out, LAST_AUDIO.end) == (DATA_START, DATA_START)
    assert len(layout.sessions) == 1
    audio, data = layout.tracks[:-1], layout.tracks[-1]
    assert [(t.number, t.start) for t in audio] == [
        (t.number, t.start) for t in ALBUM.layout.tracks
    ]
    assert (data.number, data.kind, data.start) == (7, TrackKind.DATA, DATA_START)
    assert not data.pregap_known
    # The album's own frozen metadata still describes this disc.
    assert workspace.record.metadata.title == ALBUM.title
    assert len(workspace.record.tracks) == len(ALBUM.layout.tracks)


@pytest.mark.parametrize("method", [GapMethod.A, GapMethod.AUTO])
def test_gap_detection_finds_every_audio_gap_and_leaves_the_data_pregap_open(
    tmp_path: Path, method: GapMethod
) -> None:
    workspace = _workspace(tmp_path)

    result = discover_drive_layout(
        workspace.drive, CancellationToken(), settings=GapSettings(method)
    )

    found = {track.number: track for track in result.layout.tracks}
    for track in ALBUM.layout.tracks:
        assert found[track.number] == track
    assert not found[7].pregap_known and not found[7].data_boundary_assumed
    assert [issue.track_number for issue in result.issues] == [7]
    assert unresolved_audio_layout(result.layout, include_indices=True) == (7,)
    # Until the boundary is settled the sixth track is not read at all.
    assert result.layout.audio_regions() == ((0, LAST_AUDIO.start),)


def test_the_simulated_drive_reads_the_audio_coded_pregap_but_no_data_as_audio(
    tmp_path: Path,
) -> None:
    workspace = _workspace(tmp_path)
    cancel = CancellationToken()
    connection = workspace.backend.connect(workspace.backend.info.identifier, cancel)

    pause = connection.read_audio(
        SectorAddress(PREGAP_START),
        SectorCount(DATA_CODED_START - PREGAP_START),
        cancel,
        bypass_cache=False,
        c2=False,
    )

    assert pause.data == bytes((DATA_CODED_START - PREGAP_START) * 2352)
    with pytest.raises(DeviceError) as refused:
        connection.read_audio(
            SectorAddress(DATA_CODED_START),
            SectorCount(1),
            cancel,
            bypass_cache=False,
            c2=False,
        )
    assert refused.value.code == DeviceErrorCode.OUT_OF_RANGE
    connection.close()


def test_the_sixth_track_is_extracted_to_the_assumed_end_and_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _workspace(tmp_path / "workspace")
    layout = _assumed_layout(workspace)
    data = layout.tracks[-1]
    assert data.data_boundary_assumed and not data.pregap_known
    assert not any(index.number == 0 for index in data.indices)
    assert not unresolved_audio_layout(layout, include_indices=True)
    assert layout.audio_regions() == ((0, DATA_CODED_START),)

    requested: list[tuple[int, int]] = []
    read_audio = DemoConnection.read_audio

    def recorded(
        self: DemoConnection,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        requested.append((start, start + count))
        return read_audio(self, start, count, cancel, bypass_cache=bypass_cache, c2=c2)

    monkeypatch.setattr(DemoConnection, "read_audio", recorded)
    drive = workspace.drive.with_layout(layout)
    assert drive.secure_settings is not None
    output = tmp_path / "output"
    output.mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        [track.number for track in ALBUM.layout.tracks],
        {},
        output,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=replace(drive.secure_settings, use_c2=True),
            gap_policy=GapPolicy.PREVIOUS,
            use_accuraterip=True,
        ),
        output_mode=OutputMode.TRACKS,
        create_cue=True,
    )

    result = extract(
        plan,
        drive,
        CancellationToken(),
        lambda _: None,
        AccurateRipProvider(workspace.resources),
        FetchMode.OFFLINE,
    )

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert requested and max(end for _, end in requested) == DATA_CODED_START

    sixth = result.tracks[-1]
    assert sixth.number == 6 and sixth.output is not None
    assert not sixth.missing_ranges
    assert sixth.accuraterip.status == VerificationStatus.UNAVAILABLE
    with wave.open(str(sixth.output), "rb") as stream:
        delivered = stream.readframes(stream.getnframes())
    program = (PREGAP_START - LAST_AUDIO.start) * 2352
    pause = (DATA_CODED_START - PREGAP_START) * 2352
    clean = AlbumPcm(ALBUM.layout)
    assert delivered[:program] == clean.read(
        plan.tracks[-1].audio.output.start,
        SampleFrameCount((PREGAP_START - LAST_AUDIO.start) * 588),
    )
    # The audio-coded second of the data pregap stays with the track.
    assert delivered[program:] == bytes(pause)

    assert FACT in result.warnings
    (assumption,) = [w for w in result.warnings if w.startswith(ASSUMPTION_START)]
    document: Any = manifest_document(plan, result)
    assert FACT in document["result"]["warnings"]
    assert assumption in document["result"]["warnings"]
    recorded_data = document["plan"]["layout"]["tracks"][-1]
    assert recorded_data["data_boundary_assumed"] is True
    assert recorded_data["pregap_known"] is False
    planned = document["plan"]["tracks"][-1]["audio"]
    assert planned["output"]["end"] == DATA_CODED_START * 588

    report = result_text(result)
    track_six = report.split("\nTrack  6\n")[1]
    assert (
        "     Sectors 5550 - 6674\n"
        "     Pre-gap of following data track 07 not measured\n"
    ) in track_six
    assert "     Copy OK" in track_six
    assert f"Warning: {FACT}" in report and f"Warning: {assumption}" in report
    assert "not measured" not in report.split("\nTrack  6\n")[0]

    (sheet,) = result.cue_sheets
    cue = sheet.read_text(encoding="utf-8")
    assert "TRACK 06 AUDIO" in cue and "TRACK 07" not in cue
    assert "the pregap of data track 07 was not measured" in cue


def test_a_cue_sheet_is_created_in_the_window_after_detection_leaves_the_pregap_open(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.controller.load_virtual("quick", Scenario.DATA_PREGAP_UNREADABLE)
    destination = tmp_path / "Audio.cue"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *_args: (str(destination), "")
    )

    window.controller.execute("cue_single")

    qtbot.waitUntil(
        lambda: "Saved CUE sheet" in window.profiles.notice.text(), timeout=20000
    )
    drive = window.controller.audio_drive
    assert isinstance(drive, HardwareDrive)
    data = drive.layout.tracks[-1]
    assert data.data_boundary_assumed and not data.pregap_known
    assert all(track.pregap_known for track in drive.layout.tracks[:-1])
    sheet = destination.read_text()
    assert "TRACK 06 AUDIO" in sheet and "TRACK 07" not in sheet
    assert "the pregap of data track 07 was not measured" in sheet
