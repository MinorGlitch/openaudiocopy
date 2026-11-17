"""CD-Text files preserve separate language blocks and disclose format losses."""

from dataclasses import replace
from importlib.resources import files
from pathlib import Path

import pytest

from openaudiocopy.application.cdtext_files import (
    CdtMetadataProvider,
    prepare_cdt,
    read_cdt,
    write_cdt,
)
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.disc_metadata.cdtext import TextField
from openaudiocopy.core.disc_metadata.cdtext_packs import MAX_PACKS, PACK_BYTES
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.demo.catalog import ALBUMS
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.model import AlbumMetadata, DiscRecord, TrackRecord


def record() -> DiscRecord:
    return DiscRecord(
        metadata=AlbumMetadata(title="Album", artist="Artist", year="2026"),
        tracks=(
            TrackRecord(
                number=1,
                title="One",
                artist="Artist",
                start=SectorAddress(0),
                duration=SectorCount(300),
            ),
            TrackRecord(
                number=2,
                title="Two",
                start=SectorAddress(300),
                duration=SectorCount(300),
            ),
        ),
        lead_out=SectorAddress(600),
        tags=(("CUSTOM", "Preserved in the native library"),),
    )


def test_export_then_import_preserves_supported_fields_and_warns_about_others(
    tmp_path: Path,
) -> None:
    current = record()
    cancel = CancellationToken()
    prepared = prepare_cdt(current, 0x09, 0, cancel)
    assert prepared.notices == ("Not included in CD-Text: CUSTOM, year.",)
    destination = tmp_path / "album.cdt"
    write_cdt(prepared, destination, cancel)
    parsed = read_cdt(destination, (1, 2), cancel)
    assert len(parsed.blocks) == 1
    assert parsed.blocks[0].language == prepared.block.language
    assert set(parsed.blocks[0].fields) == set(prepared.block.fields)
    assert not list(tmp_path.glob(".oac-cdt-*"))
    assert current.content_hash == record().content_hash


@pytest.mark.parametrize("scope", ("album", "track"))
def test_repeated_native_values_are_not_flattened(scope: str) -> None:
    current = record()
    repeated = (("COMPOSER", "One"), ("COMPOSER", "Two"))
    if scope == "album":
        current = replace(
            current,
            metadata=replace(current.metadata, composer="One; Two"),
            tags=repeated,
        )
    else:
        current = replace(
            current,
            tracks=(
                replace(current.tracks[0], composer="One; Two", tags=repeated),
                current.tracks[1],
            ),
        )
    with pytest.raises(ValueError, match="repeated values"):
        prepare_cdt(current, 0x09, 0, CancellationToken())

    selected = TextField(0 if scope == "album" else 1, "COMPOSER", "Two")
    prepared = prepare_cdt(
        current, 0x09, 0, CancellationToken(), selections=(selected,)
    )
    assert selected in prepared.block.fields
    assert (
        TextField(selected.track, "COMPOSER", "One; Two") not in prepared.block.fields
    )
    assert (current.tags if scope == "album" else current.tracks[0].tags) == repeated

    with pytest.raises(ValueError, match="original value"):
        prepare_cdt(
            current,
            0x09,
            0,
            CancellationToken(),
            selections=(TextField(selected.track, "COMPOSER", "Invented"),),
        )


def test_no_drive_or_network_is_needed_for_multilingual_file_lookup(
    tmp_path: Path,
) -> None:
    raw = files("openaudiocopy.demo").joinpath("data/quick.cdtext-languages.bin")
    path = tmp_path / "languages.cdt"
    path.write_bytes(raw.read_bytes()[4:])
    layout = next(album.layout for album in ALBUMS if album.key == "quick")
    result = CdtMetadataProvider(path).lookup(
        layout, CancellationToken(), mode=FetchMode.OFFLINE
    )
    assert [c.description for c in result.candidates] == ["English", "French"]
    assert [c.record.metadata.title for c in result.candidates] == [
        "Open Horizons · short test disc",
        "Horizons ouverts",
    ]


def test_cancelled_export_preserves_previous_file(tmp_path: Path) -> None:
    prepared = prepare_cdt(record(), 0x09, 0, CancellationToken())
    destination = tmp_path / "album.cdt"
    destination.write_bytes(b"existing file")
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        write_cdt(prepared, destination, cancel)
    assert destination.read_bytes() == b"existing file"
    assert not list(tmp_path.glob(".oac-cdt-*"))


def test_oversized_and_damaged_files_fail_before_providing_metadata(
    tmp_path: Path,
) -> None:
    path = tmp_path / "invalid.cdt"
    path.write_bytes(bytes(MAX_PACKS * PACK_BYTES + 6))
    with pytest.raises(ValueError):
        read_cdt(path, (1, 2), CancellationToken())
    data = bytearray(prepare_cdt(record(), 0x09, 0, CancellationToken()).data)
    data[7] ^= 0x80
    path.write_bytes(data)
    with pytest.raises(ValueError):
        read_cdt(path, (1, 2), CancellationToken())
