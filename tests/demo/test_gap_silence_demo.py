"""Gap workflows use the ordinary hardware session and closed demo services."""

from pathlib import Path

import pytest

from openaudiocopy.application.gaps import analyze_drive_gaps
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.analysis.gaps import GapStatus
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import ALBUMS, Album, Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace

GAP_SCENARIOS = (
    Scenario.CLEAN,
    Scenario.GAP_AUDIO,
    Scenario.GAP_RECOVERABLE,
    Scenario.GAP_UNREADABLE,
)

# The gap scenarios only change the first track's pregap. Every scenario runs
# on the short album and on the album without a first pregap, where the branch
# taken depends on both. The other albums differ in length, track count or a
# data session, which the scenario does not touch, so one scenario each.
GAP_MEASUREMENTS = (
    *((album_by_key("quick"), scenario) for scenario in GAP_SCENARIOS),
    *((album_by_key("zero"), scenario) for scenario in GAP_SCENARIOS),
    (album_by_key("horizons"), Scenario.CLEAN),
    (album_by_key("night"), Scenario.GAP_AUDIO),
    (album_by_key("extra"), Scenario.GAP_UNREADABLE),
)


@pytest.mark.parametrize(
    ("album", "scenario"),
    GAP_MEASUREMENTS,
    ids=[f"{album.key}-{scenario.name}" for album, scenario in GAP_MEASUREMENTS],
)
def test_virtual_albums_gap_measurements(
    tmp_path: Path, album: Album, scenario: Scenario
) -> None:
    workspace = open_workspace(tmp_path, album, scenario)
    token = CancellationToken()
    discovery = discover_drive_layout(workspace.drive, token)
    drive = workspace.drive.with_layout(discovery.layout)
    result = analyze_drive_gaps(drive, token, secure=drive.secure_settings)
    assert len(result.gaps) == len(album.seconds)
    if album.first_pregap_sectors == 0:
        # A first track at sector zero has no pregap for these conditions to
        # place hidden audio or read errors in.
        assert result.gaps[0].status == GapStatus.EMPTY
    elif scenario == Scenario.GAP_AUDIO:
        first = result.gaps[0]
        assert first.status == GapStatus.SOUND
        assert first.measurement is not None
        assert first.measurement.silence_percent == 50
        assert first.measurement.first_sound == 44100
        assert first.measurement.last_sound == 132299
    elif scenario == Scenario.GAP_UNREADABLE:
        assert result.gaps[0].status == GapStatus.INCONCLUSIVE
    else:
        assert result.gaps[0].status == GapStatus.SILENT
    assert result.gaps[1].status == GapStatus.SILENT
    assert result.gaps[2].status == GapStatus.EMPTY


@pytest.mark.parametrize("album", ALBUMS, ids=lambda a: a.key)
def test_hidden_audio_preserves_frozen_program_area_responses(album: Album) -> None:
    clean = AlbumPcm(album.layout)
    hidden = AlbumPcm(album.layout, hidden_audio=True)
    # Independently compare the entire program; all service fixtures remain valid.
    for sector in range(
        album.layout.tracks[0].start,
        album.layout.tracks[len(album.seconds) - 1].end,
        400,
    ):
        start, count = SampleFramePosition(sector * 588), SampleFrameCount(400 * 588)
        assert hidden.read(start, count) == clean.read(start, count)


def test_disc_removal_invalidates_the_entire_analysis(tmp_path: Path) -> None:
    workspace = open_workspace(tmp_path, ALBUMS[1], Scenario.MEDIA_CHANGE)
    token = CancellationToken()
    layout = discover_drive_layout(workspace.drive, token).layout
    with pytest.raises(DeviceError, match="changed"):
        analyze_drive_gaps(workspace.drive.with_layout(layout), token)
