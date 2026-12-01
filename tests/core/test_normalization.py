"""Extraction gain against integer rules and independent PCM expectations."""

import io
import struct
from dataclasses import replace
from pathlib import Path

import pytest
from support.audio import read_wave
from support.indexed_disc import PCM, indexed_drive, interval
from support.oracles.processing import NORMALIZE, reference_fade, reference_normalize

from openaudiocopy.core.control import CancellationToken, JobCancelled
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
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.normalization import (
    NormalizationDecision,
    NormalizationSettings,
    normalization_gain,
)
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import AudioFile, OutputMode, OutputSpan
from openaudiocopy.core.models.processing import FadeSettings, PcmProcessing
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.pcm import PcmSpool
from openaudiocopy.outputs.report import result_text


@pytest.mark.parametrize(
    ("peak", "decision", "gain"),
    [
        (0, NormalizationDecision.SILENCE, (1, 1)),
        (27850, NormalizationDecision.APPLIED, (32111, 27850)),
        (27851, NormalizationDecision.WITHIN_THRESHOLDS, (1, 1)),
        (32439, NormalizationDecision.WITHIN_THRESHOLDS, (1, 1)),
        (32440, NormalizationDecision.APPLIED, (32111, 32440)),
        (32768, NormalizationDecision.APPLIED, (32111, 32768)),
    ],
)
def test_strict_thresholds(
    peak: int, decision: NormalizationDecision, gain: tuple[int, int]
) -> None:
    result = normalization_gain(NORMALIZE, peak)
    assert result.decision == decision
    assert (result.numerator, result.denominator) == gain


@pytest.mark.parametrize(
    "changes",
    [
        dict(enabled=1),
        dict(target_percent=True),
        dict(target_percent=101),
        dict(lower_percent=99, upper_percent=85),
    ],
)
def test_typed_settings_reject_invalid_values(changes: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        replace(NORMALIZE, **changes)  # type: ignore[bad-argument-type]


def sink_for(
    pcm: bytes,
    token: CancellationToken,
    *,
    fades: FadeSettings | None = None,
    settings: NormalizationSettings = NORMALIZE,
) -> tuple[ProcessingSink, io.BytesIO]:
    file = AudioFile(
        "a.wav",
        1,
        (
            OutputSpan(
                1,
                SampleRange(SampleFramePosition(0), SampleFramePosition(len(pcm) // 4)),
                SampleFramePosition(0),
            ),
        ),
        processing=PcmProcessing(fades or FadeSettings(), settings),
    )
    stream = io.BytesIO()
    sink = ProcessingSink(
        file,
        PcmSpool(stream),
        token,
        scratch=io.BytesIO() if settings.enabled else None,
    )
    return sink, stream


@pytest.mark.parametrize("chunk", [1, 3, 588, 1000])
@pytest.mark.parametrize("faded", [False, True])
@pytest.mark.parametrize("last", [-32768, 0, 19000])
def test_complete_stereo_peak_gain_and_tail(chunk: int, faded: bool, last: int) -> None:
    pcm = struct.pack("<hh", 81, -124) * 600 + struct.pack("<hh", 0, last)
    fades = (
        FadeSettings(SampleFrameCount(700), SampleFrameCount(690))
        if faded
        else FadeSettings()
    )
    sink, stream = sink_for(pcm, CancellationToken(), fades=fades)
    for offset in range(0, len(pcm), chunk * 4):
        sink.write(pcm[offset : offset + chunk * 4])
    assert stream.getvalue() == b""  # Gain waits for the complete file.
    sink.finish()
    expected = reference_normalize(
        pcm, reference_fade(pcm, fades.fade_in_frames, fades.fade_out_frames)
    )
    assert stream.getvalue() == expected
    assert sink.result and sink.result.source_peak == max(124, abs(last))
    assert sink.result.output_peak == max(
        map(abs, struct.unpack(f"<{len(expected) // 2}h", expected))
    )


@pytest.mark.parametrize(
    "settings",
    [
        NORMALIZE,
        replace(NORMALIZE, enabled=False),
        replace(NORMALIZE, target_percent=0),
    ],
)
def test_silence_and_zero_target(settings: NormalizationSettings) -> None:
    for pcm in (bytes(28), struct.pack("<hh", -123, 45) * 7):
        sink, stream = sink_for(pcm, CancellationToken(), settings=settings)
        sink.write(pcm)
        sink.finish()
        assert stream.getvalue() == (
            reference_normalize(pcm, target=settings.target_percent)
            if settings.enabled
            else pcm
        )


@pytest.mark.parametrize("mode", list(OutputMode))
@pytest.mark.parametrize("block", [1, 7, 32])
def test_all_arrangements_normalize_per_file_without_rereading(
    tmp_path: Path, mode: OutputMode, block: int
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(read_sectors=SectorCount(block), use_accuraterip=False),
        operation=ExtractionOperation.TEST_COPY,
        output_mode=mode,
        catalog=CatalogSettings() if mode == OutputMode.CATALOG else None,
        selection=interval(1, 11) if mode == OutputMode.RANGE else None,
        normalization=NORMALIZE,
    )
    events = []
    result = ExtractionJob(
        plan, drive, CancellationToken(), ExtractionProgress(plan, events.append)
    ).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert all(t.comparison == PassComparison.MATCH for t in result.tracks)
    for track, read_result in zip(plan.tracks, result.tracks, strict=True):
        raw = PCM[track.audio.output.start * 4 : track.audio.output.end * 4]
        peak = max(map(abs, struct.unpack(f"<{len(raw) // 2}h", raw)))
        assert all(p.source_peak == peak for p in read_result.passes)
    assert events[-1].work_done == events[-1].work_total
    assert [e.work_done for e in events] == sorted(e.work_done for e in events)
    assert any(e.phase == JobPhase.PROCESSING for e in events)
    for file, output in zip(plan.output.files, result.outputs, strict=True):
        raw = b"".join(PCM[s.source.start * 4 : s.source.end * 4] for s in file.spans)
        fades = file.processing.fades
        expected = reference_normalize(
            raw, reference_fade(raw, fades.fade_in_frames, fades.fade_out_frames)
        )
        assert read_wave(output.path) == expected
        assert output.processing and output.processing.source_peak == max(
            map(abs, struct.unpack(f"<{len(raw) // 2}h", raw))
        )
    # Same command count as the existing pipeline with gain disabled.
    separate = tmp_path / "baseline"
    separate.mkdir()
    baseline = replace(
        plan,
        job_id="a" * 32,
        destination=separate,
        range_name="Baseline",
        normalization=NormalizationSettings(),
    )
    other = ExtractionJob(baseline, indexed_drive(), CancellationToken()).run()
    assert other.phase == JobPhase.COMPLETED, other.failure
    assert [[p.read_commands for p in t.passes] for t in result.tracks] == [
        [p.read_commands for p in t.passes] for t in other.tracks
    ]
    assert [[p.digest for p in t.passes] for t in result.tracks] == [
        [p.digest for p in t.passes] for t in other.tracks
    ]
    log = result_text(result)
    assert "Peak level" in log and "Normalize to" in log
    assert "source audio, not normalized outputs" in log


def test_cancel_during_normalization_does_not_publish(tmp_path: Path) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        normalization=NORMALIZE,
    )
    token = CancellationToken()
    result = ExtractionJob(
        plan,
        drive,
        token,
        ExtractionProgress(
            plan, lambda e: token.cancel() if e.phase == JobPhase.PROCESSING else None
        ),
    ).run()
    assert result.phase == JobPhase.CANCELLED and not result.outputs
    assert result.file_passes[0].status == PassStatus.CANCELLED
    assert not tuple(plan.output_directory.rglob("*.pcm"))
    assert result.tracks[0].passes[0].status == PassStatus.COMPLETE


def test_incomplete_input_and_cancel_reject_finish() -> None:
    pcm = struct.pack("<hh", 1, -10) * 4
    token = CancellationToken()
    sink, stream = sink_for(pcm, token)
    sink.write(pcm[:4])
    with pytest.raises(ValueError):
        sink.finish()
    token.cancel()
    with pytest.raises(JobCancelled):
        sink.finish()
    assert not stream.getvalue()


NORMALIZE = NormalizationSettings(enabled=True)


class ChangingLevel:
    def __init__(self) -> None:
        self.calls = 0

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        self.calls += 1
        value = self.calls * 100
        return struct.pack("<hh", value, -value) * count


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
def test_gain_cannot_hide_different_original_reads(
    tmp_path: Path, mode: OutputMode
) -> None:
    pcm = ChangingLevel()
    layout = DiscLayout(
        "changing-level",
        (DiscTrack(1, SectorAddress(0), SectorAddress(1)),),
        SectorAddress(1),
    )
    drive = VirtualDrive(layout, pcm)
    plan = make_plan(
        drive.info,
        layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=mode,
        operation=ExtractionOperation.TEST_COPY,
        normalization=NORMALIZE,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert pcm.calls == 2
    test, copy = result.file_passes
    assert (
        test.digest == copy.digest
    )  # The differing levels normalize to identical PCM.
    assert test.source_digest != copy.source_digest
    assert result.tracks[0].comparison == PassComparison.MISMATCH
    assert (
        compare_file_passes(result.file_passes, result.tracks)
        == PassComparison.MISMATCH
    )
    assert read_wave(result.outputs[0].path) == struct.pack("<hh", 32111, -32111) * 588


@pytest.mark.parametrize("kind", [ReadPass.TEST, ReadPass.COPY])
def test_skip_leaves_no_partial_normalized_file_and_preserves_progress(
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
        normalization=NORMALIZE,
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
    first = result.tracks[0].pass_result(kind)
    assert first and first.status == PassStatus.SKIPPED
    assert events[-1].work_done == events[-1].work_total
    assert [e.work_done for e in events] == sorted(e.work_done for e in events)
    assert not tuple(plan.output_directory.rglob("*.pcm"))
    expected_numbers = [1, 2] if kind == ReadPass.TEST else [2]
    assert [o.track_numbers[0] for o in result.outputs] == expected_numbers


def test_gain_output_failure_keeps_source_pass_and_never_publishes(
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
        normalization=NORMALIZE,
    )

    def fail_write(self: PcmSpool, pcm: bytes) -> int:
        raise OSError("Simulated full output disk")

    monkeypatch.setattr(PcmSpool, "write", fail_write)
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.FAILED and not result.outputs
    assert result.tracks[0].passes[0].status == PassStatus.COMPLETE
    assert result.file_passes[0].status == PassStatus.FAILED
    assert not tuple(plan.output_directory.rglob("*.pcm"))


def test_negative_offset_padding_remains_incomplete_results(tmp_path: Path) -> None:
    raw = struct.pack("<hh", 100, -200) * 588
    layout = DiscLayout(
        "padding", (DiscTrack(1, SectorAddress(0), SectorAddress(1)),), SectorAddress(1)
    )
    drive = VirtualDrive(layout, MemoryPcm(raw))
    plan = make_plan(
        drive.info,
        layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False,
            read_offset_frames=SampleFrameOffset(-47),
            missing_samples=MissingSamples.PAD_SILENCE,
        ),
        normalization=NORMALIZE,
        operation=ExtractionOperation.TEST_COPY,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    expected = bytes(47 * 4) + struct.pack("<hh", 16055, -32111) * (588 - 47)
    assert read_wave(result.outputs[0].path) == expected
    assert result.tracks[0].comparison == PassComparison.INCOMPLETE
    assert all(
        c.coverage and not c.coverage.complete for c in result.tracks[0].checksums
    )
    assert (
        "Peak measured from delivered audio; source coverage is incomplete"
        in result_text(result)
    )
