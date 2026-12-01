"""Gap boundaries the disc gives no position for, in the virtual workspace."""

import wave
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.layout.requirements import (
    unresolved_audio_layout,
    without_undetermined_gaps,
)
from openaudiocopy.core.layout.settings import GapAccuracy, GapMethod, GapSettings
from openaudiocopy.core.models.disc import TrackIndex
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.manifest import manifest_document

ALBUM = album_by_key("quick")
SECOND, THIRD, FOURTH = ALBUM.layout.tracks[1:4]


@pytest.fixture(autouse=True)
def fast_offline_virtual_drive(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("The virtual workspace attempted a live request")

    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    monkeypatch.setattr(HttpxTransport, "send", forbidden)


@pytest.mark.parametrize("method", [GapMethod.A, GapMethod.B, GapMethod.C])
@pytest.mark.parametrize("accuracy", tuple(GapAccuracy))
def test_catalog_frames_on_boundaries_give_one_approximate_and_one_open_gap(
    tmp_path: Path, method: GapMethod, accuracy: GapAccuracy
) -> None:
    workspace = open_workspace(tmp_path, ALBUM, Scenario.GAP_NO_POSITION)

    result = discover_drive_layout(
        workspace.drive, CancellationToken(), settings=GapSettings(method, accuracy)
    )

    found = {track.number: track for track in result.layout.tracks}
    # One frame without a position lies on the second track's boundary. That
    # sector is counted to the first track, so the pregap starts after it.
    assert found[2].indices[0] == TrackIndex(
        0, SectorAddress(SECOND.pregap_start + 1), approximate=True
    )
    assert found[2].indices[1:] == SECOND.indices[1:]
    # Two lie across the fourth track's boundary, so its gap stays open. The
    # third track's indices are still found in the audio before them.
    assert not found[4].pregap_known
    assert [issue.track_number for issue in result.issues] == [4]
    # The third track follows on without a gap. The frame without a position
    # just before it does not become a one-sector pregap.
    for number in (1, 3, 5, 6):
        assert found[number] == ALBUM.layout.tracks[number - 1]


def test_a_damaged_frame_on_a_boundary_is_read_anew_before_the_gap_is_placed(
    tmp_path: Path,
) -> None:
    workspace = open_workspace(tmp_path, ALBUM, Scenario.GAP_Q_ERRORS)

    # Inaccurate asks for each sector once, so only the reread at the
    # boundary makes the drive read the damaged frame from the disc again.
    result = discover_drive_layout(
        workspace.drive,
        CancellationToken(),
        settings=GapSettings(GapMethod.A, GapAccuracy.INACCURATE),
    )

    assert result.complete, result.issues
    # Without that reread the gap would start one sector late, marked as
    # known to within one sector.
    assert result.layout.tracks[3] == FOURTH


def test_an_open_gap_is_extracted_as_none_and_reported(tmp_path: Path) -> None:
    workspace = open_workspace(tmp_path / "workspace", ALBUM, Scenario.GAP_NO_POSITION)
    token = CancellationToken()
    detected = discover_drive_layout(
        workspace.drive, token, settings=GapSettings(GapMethod.A)
    ).layout
    open_tracks = unresolved_audio_layout(detected, include_indices=True)
    assert open_tracks == (4,)

    layout = without_undetermined_gaps(detected, open_tracks)

    assert not unresolved_audio_layout(layout, include_indices=True)
    by_number = {track.number: track for track in layout.tracks}
    assert by_number[4].gap_assumed and by_number[4].pregap_start == FOURTH.start
    assert by_number[3] == THIRD
    assert not by_number[2].gap_assumed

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
            use_accuraterip=True,
        ),
        output_mode=OutputMode.IMAGE,
    )
    result = extract(
        plan,
        drive,
        token,
        lambda _: None,
        AccurateRipProvider(workspace.resources),
        FetchMode.OFFLINE,
    )

    assert result.phase == JobPhase.COMPLETED, result.failure
    assumed = [
        warning for warning in result.warnings if "could not determine" in warning
    ]
    assert [warning[:9] for warning in assumed] == ["Track 04:"]
    document: Any = manifest_document(plan, result)
    assert assumed[0] in document["result"]["warnings"]

    (sheet,) = result.cue_sheets
    cue = sheet.read_text(encoding="utf-8")
    assert 'REM WARNING "Track 02 INDEX 00 is known to within one sector"' in cue
    assert "Track 04: its gap and higher indices could not be determined" in cue
    # The fourth track is written without the INDEX 00 nothing measured.
    fourth = cue[cue.index("TRACK 04 AUDIO") : cue.index("TRACK 05 AUDIO")]
    assert "INDEX 00" not in fourth and "INDEX 01" in fourth
    second = cue[cue.index("TRACK 02 AUDIO") : cue.index("TRACK 03 AUDIO")]
    assert "INDEX 00" in second

    # The audio itself does not depend on where the gaps were placed.
    (image,) = [item.path for item in result.outputs if item.path.suffix == ".wav"]
    with wave.open(str(image), "rb") as stream:
        delivered = stream.readframes(stream.getnframes())
    (file,) = plan.output.files
    clean = AlbumPcm(ALBUM.layout)
    assert delivered == b"".join(
        clean.read(span.source.start, span.source.frames) for span in file.spans
    )
