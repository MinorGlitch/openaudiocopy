"""Independent catalog probes for offsets, hidden reads and source history."""

import struct
import zlib
from pathlib import Path

import pytest
from core.test_catalog_extraction import reference_fade
from core.test_selected_extraction import read_wave

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.checksums import ChecksumAlgorithm
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFrameOffset,
    SampleFramePosition,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import VirtualDrive


class AddressedPcm:
    def __init__(self) -> None:
        self.calls: list[tuple[int, int]] = []

    @staticmethod
    def expected(start: int, frames: int) -> bytes:
        return b"".join(
            struct.pack("<hh", (p * 79) % 65536 - 32768, (p * 23) % 65536 - 32768)
            for p in range(start, start + frames)
        )

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        self.calls.append((start, count))
        return self.expected(start, count)


@pytest.mark.parametrize("offset", [-47, 0, 47])
@pytest.mark.parametrize("block", [1, 32])
def test_catalog_offsets_are_applied_before_file_relative_fades(
    tmp_path: Path, offset: int, block: int
) -> None:
    audio = AddressedPcm()
    layout = DiscLayout(
        "catalog-review",
        (DiscTrack(1, SectorAddress(0), SectorAddress(375)),),
        SectorAddress(375),
    )
    source = VirtualDrive(layout, audio)
    plan = make_plan(
        source.info,
        layout,
        [1],
        {1: "Preview"},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(block),
            read_offset_frames=SampleFrameOffset(offset),
            use_accuraterip=True,
            use_ctdb=True,
        ),
        output_mode=OutputMode.CATALOG,
        catalog=CatalogSettings(1, 2, 2, 2),
    )
    result = ExtractionJob(plan, source, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    expected_source = audio.expected(44100 + offset, 88200)
    expected_output = reference_fade(expected_source, 88200, 88200)
    assert read_wave(result.outputs[0].path) == expected_output
    assert result.file_passes[0].source_digest is not None
    assert (
        result.file_passes[0].source_digest.crc32
        == f"{zlib.crc32(expected_source):08X}"
    )
    assert result.outputs[0].digest.crc32 == f"{zlib.crc32(expected_output):08X}"
    assert result.tracks[0].accuraterip.status == VerificationStatus.INCOMPLETE
    assert result.ctdb[0].status == VerificationStatus.INCOMPLETE
    assert not result.repair_audio
    # The hardware sector interface can round only the two edge sectors. It must
    # never turn this two-second excerpt into a five-second verification read.
    assert min(start for start, _ in audio.calls) >= 44100 + offset - 587
    assert max(start + frames for start, frames in audio.calls) <= 132300 + offset + 587
    for checksum in result.tracks[0].checksums:
        assert checksum.coverage is not None
        assert checksum.coverage.frame_count == 88200
        assert checksum.coverage.start_frame == 44100
        if checksum.definition.algorithm == ChecksumAlgorithm.CRC32:
            assert checksum.value == f"{zlib.crc32(expected_source):08X}"


def test_boundary_padding_is_not_promoted_to_complete_history_by_fading(
    tmp_path: Path,
) -> None:
    source = VirtualDrive(
        DiscLayout(
            "catalog-padding",
            (DiscTrack(1, SectorAddress(0), SectorAddress(75)),),
            SectorAddress(75),
        ),
        AddressedPcm(),
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            read_offset_frames=SampleFrameOffset(-47),
            missing_samples=MissingSamples.PAD_SILENCE,
            use_accuraterip=False,
        ),
        output_mode=OutputMode.CATALOG,
        catalog=CatalogSettings(60, 15, 2, 2),
    )
    result = ExtractionJob(plan, source, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    raw = bytes(47 * 4) + AddressedPcm.expected(0, 44100 - 47)
    assert read_wave(result.outputs[0].path) == reference_fade(raw, 88200, 88200)
    assert result.tracks[0].missing_ranges
    assert all(
        value.coverage is not None and not value.coverage.complete
        for value in result.tracks[0].checksums
    )
