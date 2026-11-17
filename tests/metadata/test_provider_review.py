"""Independent provider integration checks for native values and user selection."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, DriveInfo
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.output import AlbumMetadata as OutputAlbum
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.encoding.planning import extraction_tags
from openaudiocopy.external.accuraterip.metadata_parser import parse_candidates
from openaudiocopy.library.model import AlbumMetadata, DiscRecord
from openaudiocopy.metadata.selection import changes, select_changes


def source() -> tuple[DiscLayout, DiscRecord]:
    layout = DiscLayout(
        media_id="provider-review",
        tracks=(DiscTrack(1, SectorAddress(0), SectorAddress(20)),),
        lead_out=SectorAddress(20),
    )
    response = json.dumps(
        {
            "Artist": "Album One\rAlbum Two",
            "Album": "Proposed album",
            "tracks": [
                {
                    "TrackNumber": "1",
                    "Title": "Proposed title",
                    "Artist": "Singer\rGuest",
                }
            ],
        }
    ).encode()
    return layout, parse_candidates(response, layout)[0].record


def test_title_selection_does_not_replace_unchecked_native_artist_values() -> None:
    _, incoming = source()
    current = replace(
        incoming,
        metadata=AlbumMetadata(title="Old album", artist="Old album artist"),
        tags=(("ALBUMARTIST", "Old album artist"),),
        tracks=(
            replace(
                incoming.tracks[0],
                title="Old title",
                artist="Old track artist",
                tags=(("ARTIST", "Old track artist"),),
            ),
        ),
    )
    selected = tuple(
        change for change in changes(current, incoming) if change.field == "title"
    )
    accepted = select_changes(current, incoming, selected)

    assert accepted.metadata.title == "Proposed album"
    assert accepted.tracks[0].title == "Proposed title"
    assert accepted.metadata.artist == "Old album artist"
    assert accepted.tracks[0].artist == "Old track artist"
    assert accepted.tags == (("ALBUMARTIST", "Old album artist"),)
    assert accepted.tracks[0].tags == (("ARTIST", "Old track artist"),)


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
def test_provider_artist_lists_reach_optical_encoding_unchanged(
    tmp_path: Path,
    mode: OutputMode,
) -> None:
    layout, record = source()
    plan = make_plan(
        DriveInfo("review", "Provider review", True),
        layout,
        (1,),
        {1: "Proposed title"},
        tmp_path,
        output_mode=mode,
        album=OutputAlbum("Proposed album", record.metadata.artist or ""),
        performers={1: record.tracks[0].artist or ""},
        tags=AudioTags(record.tags),
        track_tags={1: record.tracks[0].tags},
    )
    values = extraction_tags(plan, plan.output.files[0]).values
    assert tuple(value for name, value in values if name == "ALBUMARTIST") == (
        "Album One",
        "Album Two",
    )
    artists = ("Singer", "Guest")
    if mode == OutputMode.IMAGE:
        artists = ("Album One", "Album Two")
    assert tuple(value for name, value in values if name == "ARTIST") == artists


def test_display_edits_replace_only_the_edited_artist_group(tmp_path: Path) -> None:
    layout, record = source()
    track_tags = (
        *record.tracks[0].tags,
        ("ALBUMARTIST", "Conflicting track-level album artist"),
        ("COMPOSER", "First composer"),
        ("COMPOSER", "Second composer"),
    )
    plan = make_plan(
        DriveInfo("review", "Provider review", True),
        layout,
        (1,),
        {1: "Edited title"},
        tmp_path,
        album=OutputAlbum("Proposed album", record.metadata.artist or ""),
        performers={1: "Edited singer"},
        composers={1: "First composer; Second composer"},
        tags=AudioTags(record.tags),
        track_tags={1: track_tags},
    )
    values = extraction_tags(plan, plan.output.files[0]).values
    assert tuple(value for name, value in values if name == "ARTIST") == (
        "Edited singer",
    )
    assert tuple(value for name, value in values if name == "ALBUMARTIST") == (
        "Album One",
        "Album Two",
    )
    assert tuple(value for name, value in values if name == "COMPOSER") == (
        "First composer",
        "Second composer",
    )


@pytest.mark.parametrize("performer", ["", "Album One; Album Two"])
def test_track_without_separate_native_artist_values_inherits_album_list(
    tmp_path: Path,
    performer: str,
) -> None:
    layout, record = source()
    plan = make_plan(
        DriveInfo("review", "Provider review", True),
        layout,
        (1,),
        {1: "Title"},
        tmp_path,
        album=OutputAlbum("Proposed album", record.metadata.artist or ""),
        performers={1: performer},
        tags=AudioTags(record.tags),
    )
    values = extraction_tags(plan, plan.output.files[0]).values
    assert tuple(value for name, value in values if name == "ARTIST") == (
        "Album One",
        "Album Two",
    )


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
def test_native_artist_lists_survive_actual_flac_publication(
    tmp_path: Path,
    mode: OutputMode,
) -> None:
    layout, record = source()
    drive = VirtualDrive(layout, MemoryPcm(bytes(20 * 588 * 4)))
    plan = make_plan(
        drive.info,
        layout,
        (1,),
        {1: "Proposed title"},
        tmp_path,
        output_mode=mode,
        album=OutputAlbum("Proposed album", record.metadata.artist or ""),
        performers={1: record.tracks[0].artist or ""},
        tags=AudioTags(record.tags),
        track_tags={1: record.tracks[0].tags},
        encodings=(OutputPreset(),),
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    encoded = next(output for output in result.outputs if output.path.suffix == ".flac")
    values = read_metadata(encoded.path).tags
    assert tuple(value for name, value in values if name == "ALBUMARTIST") == (
        "Album One",
        "Album Two",
    )
    artists = ("Singer", "Guest")
    if mode == OutputMode.IMAGE:
        artists = ("Album One", "Album Two")
    assert tuple(value for name, value in values if name == "ARTIST") == artists
