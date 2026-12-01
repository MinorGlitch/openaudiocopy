"""Catalog geometry and stereo fades compared with independent arithmetic."""

import struct
import zlib
from pathlib import Path

import pytest
from support.audio import read_wave
from support.extraction_jobs import run_extraction, saved_manifest
from support.indexed_disc import indexed_drive, interval
from support.oracles.processing import reference_fade

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.jobs.model import JobPhase, PassComparison
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.checksums import ChecksumAlgorithm
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.processing import FadeSettings, PcmProcessing
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFrameOffset,
    SampleFramePosition,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.pcm.processing import PcmProcessor
from openaudiocopy.core.planning.catalog import catalog_range
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import VirtualDrive
from openaudiocopy.outputs.report import result_text


@pytest.mark.parametrize(
    ("start", "length", "expected"),
    [
        (20, 30, (1650, 3900)),
        (70, 30, (150, 2400)),
        (80, 30, (150, 2400)),
        (0, 100, (150, 7650)),
    ],
)
def test_catalog_interval_bounds(
    start: int, length: int, expected: tuple[int, int]
) -> None:
    assert catalog_range(
        interval(150, 7650), CatalogSettings(start, length, 0, 0)
    ) == interval(*expected)


@pytest.mark.parametrize(
    "values",
    [(0, 0, 0, 0), (-1, 10, 0, 0), (0, 1, 2, 0), (0, 3, 0, -1), (0, True, 0, 0)],
)
def test_invalid_catalog_settings(values: tuple[int, int, int, int]) -> None:
    with pytest.raises(ValueError):
        CatalogSettings(*values)


@pytest.mark.parametrize("block", [1, 7, 588, 1001, 10000])
@pytest.mark.parametrize("fades", [(0, 0), (12, 0), (0, 15), (80, 70), (1000, 1000)])
def test_stereo_fades_do_not_depend_on_buffer_boundaries(
    block: int, fades: tuple[int, int]
) -> None:
    pcm = b"".join(struct.pack("<hh", -32768 + n, 32767 - 3 * n) for n in range(101))
    processor = PcmProcessor(
        PcmProcessing(
            FadeSettings(SampleFrameCount(fades[0]), SampleFrameCount(fades[1]))
        ),
        SampleFrameCount(101),
        CancellationToken(),
    )
    actual = b"".join(
        processor.process(pcm[p : p + 4 * block]) for p in range(0, len(pcm), 4 * block)
    )
    processor.finish()
    assert actual == reference_fade(pcm, *fades)
    assert len(actual) == len(pcm)


def test_separate_signed_truncation_matches_expected_interval() -> None:
    processor = PcmProcessor(
        PcmProcessing(FadeSettings(SampleFrameCount(88200), SampleFrameCount(88200))),
        SampleFrameCount(88200),
        CancellationToken(),
    )
    processor.process(bytes(21757 * 4))
    assert struct.unpack(
        "<hh", processor.process(struct.pack("<hh", -32768, 32767))
    ) == (-6088, 6088)


def test_processing_enforces_extent_and_cancellation() -> None:
    token = CancellationToken()
    processor = PcmProcessor(PcmProcessing(), SampleFrameCount(2), token)
    with pytest.raises(ValueError):
        processor.process(b"partial")
    with pytest.raises(ValueError):
        processor.process(bytes(12))
    with pytest.raises(ValueError):
        processor.finish()
    token.cancel()
    with pytest.raises(JobCancelled):
        processor.process(bytes(8))


@pytest.mark.parametrize("block", [1, 7, 32])
@pytest.mark.parametrize("gaps", list(GapPolicy))
def test_catalog_uses_read_pipeline_and_distinct_source_output_checksums(
    tmp_path: Path, block: int, gaps: GapPolicy
) -> None:
    source = indexed_drive()
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(block), gap_policy=gaps, use_accuraterip=False
        ),
        operation=ExtractionOperation.TEST_COPY,
        output_mode=OutputMode.CATALOG,
        catalog=CatalogSettings(60, 15, 2, 2),
    )
    original = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(gap_policy=gaps, use_accuraterip=False),
    )
    assert [t.audio.output for t in plan.tracks] == [
        t.audio.output for t in original.tracks
    ]
    result = run_extraction(plan, source, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert all(t.comparison == PassComparison.MATCH for t in result.tracks)
    assert not result.cue_sheets
    for track, output in zip(plan.tracks, result.outputs, strict=True):
        from support.indexed_disc import PCM

        raw = PCM[track.audio.output.start * 4 : track.audio.output.end * 4]
        expected = reference_fade(raw, 88200, 88200)
        assert read_wave(output.path) == expected
        assert output.digest.crc32 == f"{zlib.crc32(expected):08X}"
        reads = [
            r for r in result.file_passes if r.file.filename == output.source_filename
        ]
        assert all(
            r.source_digest and r.source_digest.crc32 == f"{zlib.crc32(raw):08X}"
            for r in reads
        )
        assert all(r.digest == output.digest for r in reads)
    report = result_text(result)
    assert "Catalog excerpts" in report and "Source Copy CRC" in report
    assert "Accurately ripped" not in report
    assert "CUETools DB verification" not in report
    manifest = saved_manifest(plan)
    assert manifest["plan"]["catalog"]["start_seconds"] == 60


def test_catalog_does_not_create_a_whole_disc_cue(tmp_path: Path) -> None:
    source = indexed_drive()
    with pytest.raises(ValueError, match="CUE"):
        make_plan(
            source.info,
            source.layout,
            [1],
            {},
            tmp_path,
            output_mode=OutputMode.CATALOG,
            catalog=CatalogSettings(),
            create_cue=True,
        )


def test_fade_cannot_hide_test_copy_read_disagreement(tmp_path: Path) -> None:

    from openaudiocopy.core.jobs.comparison import compare_file_passes
    from openaudiocopy.devices.virtual import FaultKind, ReadFault, VirtualDrive

    source = indexed_drive()
    source = VirtualDrive(
        source.layout,
        source._source,
        faults=(
            ReadFault(
                1, FaultKind.CORRUPT, corrupt_frames=(2 * 588,), disc_relative=True
            ),
        ),
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        operation=ExtractionOperation.TEST_COPY,
        output_mode=OutputMode.CATALOG,
        catalog=CatalogSettings(),
    )
    result = run_extraction(plan, source, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.tracks[0].comparison == PassComparison.MISMATCH
    test, copy = result.file_passes
    assert test.digest == copy.digest  # The changed first frame fades to zero.
    assert test.source_digest != copy.source_digest
    assert (
        compare_file_passes(result.file_passes, result.tracks)
        == PassComparison.MISMATCH
    )


@pytest.mark.parametrize("stage", ["cancel", "read", "write"])
def test_catalog_failure_does_not_publish_partial_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    from openaudiocopy.devices.virtual import FaultKind, ReadFault, VirtualDrive

    source = indexed_drive()
    if stage == "read":
        source = VirtualDrive(
            source.layout, source._source, faults=(ReadFault(1, FaultKind.READ_ERROR),)
        )
    token = CancellationToken()
    if stage == "cancel":
        token.cancel()
    if stage == "write":

        def fail(*args: object, **kwargs: object) -> None:
            raise OSError("Output failed")

        monkeypatch.setattr("openaudiocopy.outputs.audio.write_wave", fail)
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=OutputMode.CATALOG,
        catalog=CatalogSettings(),
    )
    result = run_extraction(plan, source, token)
    assert result.phase == (
        JobPhase.CANCELLED if stage == "cancel" else JobPhase.FAILED
    )
    assert not result.outputs
    assert not list(tmp_path.rglob("*.wav"))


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
