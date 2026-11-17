"""Whole-sector trimming and explicit retained-source/output checksum coverage."""

import io
import struct
import zlib
from pathlib import Path

import pytest
from core.test_catalog_extraction import reference_fade
from core.test_normalization import reference_normalize
from core.test_selected_extraction import interval, read_wave
from encoding.helpers import decode

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.processing import ProcessingSink
from openaudiocopy.core.jobs.model import JobPhase, PassComparison, PassStatus
from openaudiocopy.core.jobs.progress import ExtractionProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.checksums import ZeroSamples
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.normalization import NormalizationSettings
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import AudioFile, OutputMode, OutputSpan
from openaudiocopy.core.models.processing import PcmProcessing
from openaudiocopy.core.models.trimming import TrimResult
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.pcm.trimming import SilenceBounds
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.pcm import PcmSpool
from openaudiocopy.outputs.report import result_text

ZERO = bytes(2352)
PCM = b"".join(
    struct.pack("<hh", *words) * 588
    for words in (
        (0, 0),
        (0, 0),
        (1, 0),
        (0, 0),
        (0, 0),
        (0, -3),
        (0, 0),
        (0, 0),
        (4, 5),
        (0, 0),
        (0, 0),
        (0, 0),
    )
)


def trim_drive(pcm: bytes = PCM) -> VirtualDrive:
    sectors = len(pcm) // 2352
    track = DiscTrack(
        1,
        SectorAddress(0),
        SectorAddress(sectors),
        indices=(TrackIndex(1, SectorAddress(0)), TrackIndex(2, SectorAddress(6))),
    )
    return VirtualDrive(
        DiscLayout("trim-fixture", (track,), SectorAddress(sectors)), MemoryPcm(pcm)
    )


def reference_trim(pcm: bytes) -> tuple[bytes, int, int]:
    first, end = 0, len(pcm)
    # Whole logical sectors, with an incomplete final window always retained.
    while first + 2352 <= end and pcm[first : first + 2352] == ZERO:
        first += 2352
    if len(pcm) % 2352 == 0:
        while end - 2352 >= first and pcm[end - 2352 : end] == ZERO:
            end -= 2352
    return pcm[first:end], first // 4, (len(pcm) - end) // 4


@pytest.mark.parametrize("block", [1, 17, 587, 588, 1001, 10000])
@pytest.mark.parametrize(
    "pcm",
    [
        PCM,
        ZERO * 12,
        ZERO * 2 + b"\x00\x00\x00\x00",
        ZERO + struct.pack("<hh", 0, -1),
        struct.pack("<hh", 1, 0) + ZERO * 2,
    ],
)
def test_bounds_are_independent_of_packet_and_stereo_channel(
    block: int, pcm: bytes
) -> None:
    meter = SilenceBounds()
    for offset in range(0, len(pcm), block * 4):
        meter.update(pcm[offset : offset + block * 4])
    expected, leading, trailing = reference_trim(pcm)
    measured = meter.result()
    assert (measured.leading_frames, measured.trailing_frames, measured.frames) == (
        leading,
        trailing,
        len(expected) // 4,
    )


@pytest.mark.parametrize("block", [1, 7, 32])
@pytest.mark.parametrize("mode", list(OutputMode))
def test_trimmed_pipeline_keeps_source_checksums_and_exact_lengths(
    tmp_path: Path, block: int, mode: OutputMode
) -> None:
    drive = trim_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_sectors=SectorCount(block), use_accuraterip=False),
        output_mode=mode,
        operation=ExtractionOperation.TEST_COPY,
        selection=interval(1, 11) if mode == OutputMode.RANGE else None,
        catalog=CatalogSettings(0, 15, 0, 0) if mode == OutputMode.CATALOG else None,
        trim_silence=True,
    )
    events = []
    result = ExtractionJob(
        plan, drive, CancellationToken(), ExtractionProgress(plan, events.append)
    ).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.tracks[0].comparison == PassComparison.MATCH
    assert events[-1].work_done == events[-1].work_total
    assert [e.work_done for e in events] == sorted(e.work_done for e in events)
    for file, output in zip(plan.output.files, result.outputs, strict=True):
        raw = b"".join(PCM[s.source.start * 4 : s.source.end * 4] for s in file.spans)
        expected, leading, trailing = (
            reference_trim(raw) if mode != OutputMode.IMAGE else (raw, 0, 0)
        )
        assert read_wave(output.path) == expected
        assert output.digest.frames == len(expected) // 4
        assert output.processing and output.processing.trim == TrimResult(
            SampleFrameCount(len(raw) // 4),
            SampleFrameCount(leading),
            SampleFrameCount(trailing),
        )
        for read in result.file_passes:
            if read.file.filename == file.filename:
                assert (
                    read.source_digest
                    and read.source_digest.crc32 == f"{zlib.crc32(raw):08X}"
                )
                assert (
                    read.processing
                    and read.processing.retained_digest.crc32
                    == f"{zlib.crc32(expected):08X}"
                )
    assert all(
        c.definition.zero_samples == ZeroSamples.INCLUDE
        for c in result.tracks[0].checksums
    )
    assert not tuple(plan.output_directory.rglob("*.pcm"))
    text = result_text(result)
    if mode == OutputMode.IMAGE:
        assert plan.processing_warnings and result.cue_sheets
    else:
        assert "Removed" in text


@pytest.mark.parametrize("normalized", [False, True])
def test_trim_before_shortened_file_fades_and_gain(
    tmp_path: Path, normalized: bool
) -> None:
    drive = trim_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=OutputMode.CATALOG,
        catalog=CatalogSettings(0, 15, 2, 2),
        trim_silence=True,
        normalization=NormalizationSettings(enabled=normalized),
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    raw, _, _ = reference_trim(PCM)
    expected = reference_fade(raw, 88200, 88200)
    if normalized:
        expected = reference_normalize(raw, expected)
    assert read_wave(result.outputs[0].path) == expected
    assert (
        result.file_passes[0].processing
        and result.file_passes[0].processing.retained_digest.crc32
        == f"{zlib.crc32(raw):08X}"
    )


def test_empty_wav_and_flac_are_valid_and_reported(tmp_path: Path) -> None:
    drive = trim_drive(bytes(len(PCM)))
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        trim_silence=True,
        encodings=(OutputPreset(),),
        keep_wave=True,
    )
    events = []
    result = ExtractionJob(
        plan, drive, CancellationToken(), ExtractionProgress(plan, events.append)
    ).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert len(result.outputs) == 2
    for output in result.outputs:
        assert output.digest.frames == 0 and output.digest.crc32 == "00000000"
        assert (decode(output.path) if output.preset else read_wave(output.path)) == b""
    assert events[-1].work_done == events[-1].work_total
    assert "0 output stereo sample frames" in result_text(result)


@pytest.mark.parametrize("correction", [-588, -47, 47, 588])
def test_trimming_never_hides_missing_source_coverage(
    tmp_path: Path, correction: int
) -> None:
    drive = trim_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False,
            read_offset_frames=SampleFrameOffset(correction),
            missing_samples=MissingSamples.PAD_SILENCE,
        ),
        operation=ExtractionOperation.TEST_COPY,
        trim_silence=True,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.tracks[0].comparison == PassComparison.INCOMPLETE
    assert all(
        c.coverage and not c.coverage.complete for c in result.tracks[0].checksums
    )
    frames = len(PCM) // 4
    first, last = max(0, correction), min(frames, frames + correction)
    corrected = (
        bytes(max(0, -correction) * 4)
        + PCM[first * 4 : last * 4]
        + bytes(max(0, correction) * 4)
    )
    expected, _, _ = reference_trim(corrected)
    assert read_wave(result.outputs[0].path) == expected
    assert "source coverage is incomplete" in result_text(result)


def test_track_cue_preserves_audio_and_declares_effective_policy(
    tmp_path: Path,
) -> None:
    drive = trim_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        trim_silence=True,
        create_cue=True,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert read_wave(result.outputs[0].path) == PCM
    assert "INDEX 02 00:00:06" in result.cue_sheets[0].read_text()
    assert "Silence trimming is disabled for CUE output" in result.warnings[0]


def test_cancellation_during_trim_never_publishes(tmp_path: Path) -> None:
    drive = trim_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        trim_silence=True,
    )
    cancel = CancellationToken()
    result = ExtractionJob(
        plan,
        drive,
        cancel,
        ExtractionProgress(
            plan, lambda e: cancel.cancel() if e.phase == JobPhase.TRIMMING else None
        ),
    ).run()
    assert result.phase == JobPhase.CANCELLED and not result.outputs
    assert result.file_passes[0].status == PassStatus.CANCELLED
    assert result.tracks[0].passes[0].status == PassStatus.COMPLETE
    assert not tuple(plan.output_directory.rglob("*.pcm"))


def test_filtered_zero_crc_is_not_the_extraction_checksum(tmp_path: Path) -> None:
    # Interior zero words participate in the checksum too.
    pcm = struct.pack("<12h", 0, 1, 2, 0, 0, -32768, 32767, 0, 0, 0, -1, 256)
    assert f"{zlib.crc32(pcm):08X}" == "921428A1"
    file = AudioFile(
        "a.wav",
        1,
        (
            OutputSpan(
                1,
                SampleRange(SampleFramePosition(0), SampleFramePosition(6)),
                SampleFramePosition(0),
            ),
        ),
        processing=PcmProcessing(trim_silence=True),
    )
    target = io.BytesIO()
    sink = ProcessingSink(
        file, PcmSpool(target), CancellationToken(), scratch=io.BytesIO()
    )
    sink.write(pcm)
    sink.finish()
    assert sink.result and sink.result.retained_digest.crc32 == "921428A1"
    assert target.getvalue() == pcm
