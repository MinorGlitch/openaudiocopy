"""Independent core probes for silence trimming and extraction results."""

import hashlib
import struct
from pathlib import Path

import pytest
from core.test_ctdb_extraction import snapshot
from core.test_selected_extraction import indexed_drive, read_wave
from fixtures.ctdb.helpers import drive as ctdb_drive
from fixtures.ctdb.helpers import pcm as ctdb_pcm

from openaudiocopy.core.control import CancellationToken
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
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import AudioFile, OutputMode, OutputSpan
from openaudiocopy.core.models.trimming import TrimResult
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.planning.rendered import retained_file
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.pcm import PcmSpool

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
