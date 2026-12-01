"""Whole-sector trimming and explicit retained-source/output checksum coverage."""

import hashlib
import io
import struct
import zlib
from pathlib import Path

import pytest
from support.audio import read_wave
from support.ctdb import drive as ctdb_drive
from support.ctdb import pcm as ctdb_pcm
from support.ctdb import snapshot
from support.encoding import decode
from support.indexed_disc import indexed_drive, interval
from support.oracles.processing import (
    ZERO,
    reference_fade,
    reference_normalize,
    reference_trim,
)
from support.silence_trimming import PCM, trim_drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.processing import ProcessingSink
from openaudiocopy.core.jobs.comparison import compare_file_passes
from openaudiocopy.core.jobs.control import ExtractionControl
from openaudiocopy.core.jobs.model import (
    JobPhase,
    JobProgress,
    PassComparison,
    PassStatus,
)
from openaudiocopy.core.jobs.progress import ExtractionProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.checksums import ZeroSamples
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.normalization import NormalizationSettings
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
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
from openaudiocopy.core.planning.rendered import retained_file
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.pcm import PcmSpool
from openaudiocopy.outputs.report import result_text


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


ZERO = bytes(2352)


SIGNAL = struct.pack("<hh", 15, -28) * 588


class MovingSilence:
    def __init__(self) -> None:
        self.calls = 0

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        self.calls += 1
        assert start == 0 and count == 4 * 588
        if self.calls == 1:
            return ZERO + SIGNAL + ZERO * 2
        return ZERO * 2 + SIGNAL + ZERO


def test_identical_retained_output_cannot_hide_different_reads(tmp_path: Path) -> None:
    source = MovingSilence()
    layout = DiscLayout(
        "moving-silence",
        (DiscTrack(1, SectorAddress(0), SectorAddress(4)),),
        SectorAddress(4),
    )
    drive = VirtualDrive(layout, source)
    plan = make_plan(
        drive.info,
        layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        operation=ExtractionOperation.TEST_COPY,
        trim_silence=True,
    )

    result = ExtractionJob(plan, drive, CancellationToken()).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    test, copy = result.file_passes
    assert test.digest == copy.digest
    assert test.source_digest != copy.source_digest
    assert test.processing and copy.processing
    assert test.processing.retained_digest == copy.processing.retained_digest
    assert result.tracks[0].comparison == PassComparison.MISMATCH
    assert (
        compare_file_passes(result.file_passes, result.tracks)
        == PassComparison.MISMATCH
    )
    assert read_wave(result.outputs[0].path) == SIGNAL
    assert result.outputs[0].digest.sha256 == hashlib.sha256(SIGNAL).hexdigest()


@pytest.mark.parametrize("kind", [ReadPass.TEST, ReadPass.COPY])
def test_skipping_trimmed_pass_cleans_scratch_and_finishes_later_tracks(
    tmp_path: Path, kind: ReadPass
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        operation=ExtractionOperation.TEST_COPY,
        trim_silence=True,
    )
    control = ExtractionControl()
    events: list[JobProgress] = []
    requested = False

    def progress(event: JobProgress) -> None:
        nonlocal requested
        events.append(event)
        phase = JobPhase.TESTING if kind == ReadPass.TEST else JobPhase.READING
        if not requested and event.phase == phase and event.track_number == 1:
            requested = control.skip_track((1, kind))

    result = ExtractionJob(
        plan, drive, control, ExtractionProgress(plan, progress)
    ).run()

    assert requested and result.phase == JobPhase.COMPLETED, result.failure
    skipped = result.tracks[0].pass_result(kind)
    assert skipped and skipped.status == PassStatus.SKIPPED
    assert result.tracks[1].comparison == PassComparison.MATCH
    assert events[-1].work_done == events[-1].work_total
    assert [e.work_done for e in events] == sorted(e.work_done for e in events)
    assert not tuple(plan.output_directory.rglob("*.pcm"))
    assert not tuple(plan.output_directory.rglob(".staging"))
    expected = [1, 2] if kind == ReadPass.TEST else [2]
    assert [output.track_numbers[0] for output in result.outputs] == expected


def test_trim_render_failure_preserves_complete_read_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        trim_silence=True,
    )

    def fail_write(self: PcmSpool, pcm: bytes) -> int:
        raise OSError("Simulated disk full during trimmed rendering")

    monkeypatch.setattr(PcmSpool, "write", fail_write)
    result = ExtractionJob(plan, drive, CancellationToken()).run()

    assert result.phase == JobPhase.FAILED and not result.outputs
    assert result.tracks[0].passes[0].status == PassStatus.COMPLETE
    assert result.tracks[0].passes[0].digest is not None
    assert result.file_passes[0].status == PassStatus.FAILED
    assert not tuple(plan.output_directory.rglob("*.pcm"))
    assert not tuple(plan.output_directory.rglob(".staging"))


@pytest.mark.parametrize("read_sectors", [1, 3, 32])
def test_index_files_trim_independently_at_each_logical_file_origin(
    tmp_path: Path, read_sectors: int
) -> None:
    source = ZERO * 2 + SIGNAL + ZERO * 2 + SIGNAL + ZERO
    layout = DiscLayout(
        "independent-index-trim",
        (
            DiscTrack(
                1,
                SectorAddress(0),
                SectorAddress(7),
                indices=(
                    TrackIndex(1, SectorAddress(0)),
                    TrackIndex(2, SectorAddress(1)),
                    TrackIndex(3, SectorAddress(4)),
                ),
            ),
        ),
        SectorAddress(7),
    )
    drive = VirtualDrive(layout, MemoryPcm(source))
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(read_sectors),
            use_accuraterip=False,
        ),
        output_mode=OutputMode.INDICES,
        operation=ExtractionOperation.TEST_COPY,
        trim_silence=True,
    )
    events = []

    result = ExtractionJob(
        plan, drive, CancellationToken(), ExtractionProgress(plan, events.append)
    ).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert [read_wave(output.path) for output in result.outputs] == [
        b"",
        SIGNAL,
        SIGNAL,
    ]
    assert result.tracks[0].comparison == PassComparison.MATCH
    assert events[-1].work_done == events[-1].work_total
    assert [e.work_done for e in events] == sorted(e.work_done for e in events)


def test_retained_span_mapping_matches_explicit_source_addresses() -> None:
    file = AudioFile(
        filename="Range.wav",
        session_number=1,
        spans=(
            OutputSpan(
                track_number=1,
                source=SampleRange(SampleFramePosition(90), SampleFramePosition(94)),
                file_start=SampleFramePosition(0),
            ),
            OutputSpan(
                track_number=2,
                source=SampleRange(SampleFramePosition(150), SampleFramePosition(155)),
                file_start=SampleFramePosition(4),
            ),
            OutputSpan(
                track_number=3,
                source=SampleRange(SampleFramePosition(200), SampleFramePosition(206)),
                file_start=SampleFramePosition(9),
            ),
        ),
    )
    addresses = list(range(90, 94)) + list(range(150, 155)) + list(range(200, 206))

    for leading in range(file.frames + 1):
        for trailing in range(file.frames - leading + 1):
            trim = TrimResult(
                input_frames=file.frames,
                leading_frames=SampleFrameCount(leading),
                trailing_frames=SampleFrameCount(trailing),
            )
            mapped = retained_file(file, trim)
            expected = addresses[leading : file.frames - trailing]
            if not expected:
                assert mapped is None
                continue

            assert mapped is not None
            actual = []
            for span in mapped.spans:
                assert span.file_start == len(actual)
                actual.extend(range(span.source.start, span.source.end))
            assert actual == expected


def test_trimming_does_not_change_raw_accuraterip_or_ctdb_results(
    tmp_path: Path,
) -> None:
    layout = ctdb_drive().layout
    original = ctdb_pcm(83)
    source = ZERO * 2 + original[2 * 2352 : -2 * 2352] + ZERO * 2
    results = []

    for trim in (False, True):
        drive = VirtualDrive(layout, MemoryPcm(source))
        destination = tmp_path / ("trimmed" if trim else "untrimmed")
        destination.mkdir()
        plan = make_plan(
            drive.info,
            layout,
            [1, 2],
            {},
            destination,
            ExtractionSettings(use_ctdb=True),
            operation=ExtractionOperation.TEST_COPY,
            trim_silence=trim,
        )
        result = ExtractionJob(
            plan,
            drive,
            CancellationToken(),
            ctdb=snapshot(drive),
        ).run()
        assert result.phase == JobPhase.COMPLETED, result.failure
        results.append(result)

    original_result, trimmed_result = results
    assert trimmed_result.ctdb == original_result.ctdb
    assert all(result.crc32 is not None for result in trimmed_result.ctdb)
    for baseline, trimmed in zip(
        original_result.tracks, trimmed_result.tracks, strict=True
    ):
        assert baseline.accuraterip == trimmed.accuraterip
        for first, second in zip(baseline.passes, trimmed.passes, strict=True):
            assert first.digest == second.digest
            assert first.missing_ranges == second.missing_ranges
            assert [
                (check.definition, check.value, check.coverage)
                for check in first.checksums
            ] == [
                (check.definition, check.value, check.coverage)
                for check in second.checksums
            ]
    assert sum(output.digest.frames for output in trimmed_result.outputs) == (
        sum(output.digest.frames for output in original_result.outputs) - 4 * 588
    )
