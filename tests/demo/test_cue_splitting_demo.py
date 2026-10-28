"""Offline virtual extraction -> image/CUE -> split files using ordinary services."""

from pathlib import Path

import pytest
from splitting.test_split import read_audio

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.model import MetadataPreference, SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.core.models.output import AlbumMetadata, OutputMode
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode


@pytest.mark.parametrize(
    ("key", "mode", "compressed"),
    [
        ("quick", SplitMode.CORRECTED, False),
        ("quick", SplitMode.CORRECTED, True),
        ("quick", SplitMode.INDICES, False),
        ("quick", SplitMode.INDICES, True),
        ("extra", SplitMode.CORRECTED, False),
    ],
)
def test_virtual_image_round_trip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    mode: SplitMode,
    compressed: bool,
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    album = album_by_key(key)
    workspace = open_workspace(tmp_path / "workspace", album, Scenario.CLEAN)
    token = CancellationToken()
    discovered = discover_drive_layout(workspace.drive, token)
    drive = workspace.drive.with_layout(discovered.layout)
    tracks = [t for t in drive.layout.tracks if t.kind == TrackKind.AUDIO]
    plan = make_plan(
        drive.info,
        drive.layout,
        [t.number for t in tracks],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=True, use_ctdb=True, gap_policy=GapPolicy.NEXT
        ),
        output_mode=OutputMode.IMAGE,
        encodings=(OutputPreset(),) if compressed else (),
    )
    extracted = extract(
        plan,
        drive,
        token,
        lambda _: None,
        AccurateRipProvider(workspace.resources),
        FetchMode.OFFLINE,
        ctdb_provider=CTDBProvider(workspace.resources),
    )
    assert extracted.phase == JobPhase.COMPLETED, extracted.failure
    assert all(
        t.accuraterip.status == VerificationStatus.VERIFIED for t in extracted.tracks
    )
    assert extracted.ctdb[0].status == VerificationStatus.VERIFIED
    cue = extracted.cue_sheets[0]
    split_plan = prepare_split(cue, tmp_path, SplitOptions(mode), token)
    result = run_split(split_plan, token)
    assert result.status == "Completed", result.error

    # Independent source geometry, not the splitter's plan or its generated CUE.
    source = AlbumPcm(album.layout)
    expected = []
    for index, track in enumerate(tracks):
        end = tracks[index + 1].pregap_start if index + 1 < len(tracks) else track.end
        if mode == SplitMode.CORRECTED:
            spans = [(track.pregap_start, end)]
        else:
            positions = [i.position for i in track.indices]
            spans = list(zip(positions, positions[1:] + [end], strict=True))
        expected.extend(
            source.read(
                SampleFramePosition(start * 588), SampleFrameCount((stop - start) * 588)
            )
            for start, stop in spans
            if stop > start
        )
    assert [read_audio(output.path) for output in result.outputs] == expected


@pytest.mark.parametrize("preference", list(MetadataPreference))
def test_virtual_image_metadata_choice_is_used_by_naming_and_encoding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    preference: MetadataPreference,
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.CLEAN
    )
    token = CancellationToken()
    discovered = discover_drive_layout(workspace.drive, token)
    drive = workspace.drive.with_layout(discovered.layout)
    plan = make_plan(
        drive.info,
        drive.layout,
        [track.number for track in drive.layout.tracks],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, use_ctdb=False),
        output_mode=OutputMode.IMAGE,
        encodings=(OutputPreset(),),
        album=AlbumMetadata(title="Embedded album", performer="Virtual artist"),
        tags=AudioTags((("GENRE", "Original One"), ("GENRE", "Original Two"))),
    )
    extracted = extract(plan, drive, token, lambda _: None, None, FetchMode.OFFLINE)
    assert extracted.phase == JobPhase.COMPLETED, extracted.failure
    cue = extracted.cue_sheets[0]
    text = cue.read_text().replace('TITLE "Embedded album"', 'TITLE "Edited album"')
    assert 'REM GENRE "Original One"' in text
    assert 'REM GENRE "Original Two"' in text
    # Replace the authored genre list; adding another REM GENRE would preserve
    # all three values now that extraction carries native tags into its CUE.
    text = (
        "\n".join(
            line for line in text.splitlines() if not line.startswith("REM GENRE ")
        )
        + "\n"
    )
    cue.write_text('REM GENRE "Edited genre"\n' + text)

    options = SplitOptions(
        SplitMode.CORRECTED,
        encodings=(OutputPreset(),),
        naming=NamingSettings(folder="%albumtitle%"),
        metadata_preference=preference,
    )
    split_plan = prepare_split(cue, tmp_path, options, token)
    result = run_split(split_plan, token)
    assert result.status == "Completed", result.error
    if preference == MetadataPreference.CUE:
        expected_album = "Edited album"
        expected_genres = ("Edited genre",)
    else:
        expected_album = "Embedded album"
        expected_genres = ("Original One", "Original Two")
    assert result.directory.name == expected_album
    for output in result.outputs:
        tags = read_metadata(output.path).tags
        assert tuple(value for key, value in tags if key == "ALBUM") == (
            expected_album,
        )
        assert tuple(value for key, value in tags if key == "GENRE") == expected_genres
