"""Edge audio passes through the existing correction, secure and output pipeline."""

import wave
from dataclasses import replace
from pathlib import Path

import pytest
from support.builders import disc_layout, plan_for
from support.extraction_jobs import run_extraction, saved_manifest
from support.grids import all_pairs
from support.overreading import EdgeBackend

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadBlock
from openaudiocopy.core.extraction.edges import BoundaryReader
from openaudiocopy.core.extraction.samples import read_samples
from openaudiocopy.core.jobs.model import JobPhase, JobResult, PassComparison
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.edges import DiscEdge, EdgeStatus
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode, RecoveryStatus, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.outputs.logfile import read_report


def run(
    backend: EdgeBackend,
    destination: Path,
    *,
    overread: bool = False,
    mode: OutputMode = OutputMode.TRACKS,
    read_sectors: SectorCount | None = None,
    read_mode: ReadMode = ReadMode.SEQUENTIAL,
    secure: SecureSettings | None = None,
    missing_samples: MissingSamples = MissingSamples.OMIT,
) -> tuple[ExtractionPlan, JobResult]:
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    drive = drive.with_layout(
        replace(
            drive.layout,
            tracks=tuple(
                replace(t, pregap_known=True, indices_complete=True)
                for t in drive.layout.tracks
            ),
        )
    )
    drive = drive.with_declared_features(
        SecureSettings(align_reads=False, bypass_cache=True, use_c2=True)
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        destination,
        ExtractionSettings(
            use_accuraterip=False,
            read_offset_frames=SampleFrameOffset(backend.correction),
            overread=overread,
            read_sectors=read_sectors if read_sectors is not None else SectorCount(32),
            read_mode=read_mode,
            secure=secure if secure is not None else SecureSettings(),
            missing_samples=missing_samples,
        ),
        operation=ExtractionOperation.TEST_COPY,
        output_mode=mode,
        selection=SampleRange(SampleFramePosition(0), SampleFramePosition(8 * 588))
        if mode == OutputMode.RANGE
        else None,
    )
    return plan, run_extraction(plan, drive, CancellationToken())


@pytest.mark.parametrize(
    ("correction", "mode", "secure"),
    all_pairs(
        [-47, 47, -700, 700],
        [OutputMode.TRACKS, OutputMode.IMAGE, OutputMode.RANGE, OutputMode.INDICES],
        [False, True],
    ),
)
def test_corrected_pcm_and_test_copy_are_exact(
    tmp_path: Path,
    correction: int,
    mode: OutputMode,
    secure: bool,
) -> None:
    backend = EdgeBackend(correction)
    plan, result = run(
        backend,
        tmp_path,
        overread=True,
        mode=mode,
        read_sectors=SectorCount(3),
        read_mode=ReadMode.SECURE if secure else ReadMode.SEQUENTIAL,
        secure=SecureSettings(align_reads=False, use_c2=True),
    )
    assert result.phase == JobPhase.COMPLETED, result.failure
    files = list(dict.fromkeys(t.output for t in result.tracks))
    audio = b""
    for path in files:
        with wave.open(str(path), "rb") as stream:
            audio += stream.readframes(stream.getnframes())
    assert audio == backend.raw
    assert all(t.comparison == PassComparison.MATCH for t in result.tracks)
    edge = result.tracks[0 if correction < 0 else -1]
    for read in edge.passes:
        assert not read.missing_ranges
        assert read.edges[0].status == EdgeStatus.READABLE
        assert read.edges[0].edge == (
            DiscEdge.LEAD_IN if correction < 0 else DiscEdge.LEAD_OUT
        )
    assert result.directory is not None and result.log_path is not None
    saved = saved_manifest(result)
    assert saved["result"]["tracks"][0 if correction < 0 else -1]["passes"][0]["edges"]
    assert "Overread into Lead-In and Lead-Out" in read_report(result.log_path)


@pytest.mark.parametrize("correction", [-47, 47])
@pytest.mark.parametrize("enabled", [False, True])
def test_unavailable_edge_remains_missing(
    tmp_path: Path, correction: int, enabled: bool
) -> None:
    backend = EdgeBackend(correction)
    backend.edge_error = DeviceErrorCode.UNSUPPORTED
    _, result = run(
        backend, tmp_path, overread=enabled, missing_samples=MissingSamples.PAD_SILENCE
    )
    assert result.phase == JobPhase.COMPLETED, result.failure
    edge = result.tracks[0 if correction < 0 else -1]
    assert all(sum(r.frames for r in p.missing_ranges) == 47 for p in edge.passes)
    assert bool(backend.edge_reads) == enabled
    assert all(
        p.edges[0].status == EdgeStatus.UNSUPPORTED for p in edge.passes if enabled
    )


def joined_audio(result: JobResult) -> bytes:
    audio = b""
    for path in dict.fromkeys(track.output for track in result.tracks):
        with wave.open(str(path), "rb") as stream:
            audio += stream.readframes(stream.getnframes())
    return audio


@pytest.mark.parametrize("correction", [-47, 47])
@pytest.mark.parametrize("enabled", [False, True])
def test_unavailable_edge_is_left_out_without_silence(
    tmp_path: Path, correction: int, enabled: bool
) -> None:
    backend = EdgeBackend(correction)
    backend.edge_error = DeviceErrorCode.UNSUPPORTED
    _, result = run(backend, tmp_path, overread=enabled)

    # As in EAC, the file is shorter by the unavailable samples and still OK.
    assert result.phase == JobPhase.COMPLETED, result.failure
    if correction < 0:
        assert joined_audio(result) == backend.raw[47 * 4 :]
    else:
        assert joined_audio(result) == backend.raw[: -47 * 4]
    edge = result.tracks[0 if correction < 0 else -1]
    for read in edge.passes:
        assert not read.missing_ranges
        assert sum(region.frames for region in read.omitted_ranges) == 47

    assert result.log_path is not None
    log = read_report(result.log_path)
    assert "Fill up missing offset samples with silence : No\n" in log
    assert log.count("     Copy OK\n") == 2
    assert "Copy finished" not in log and "There were errors" not in log
    assert "47 unavailable stereo sample frames were left out of the file" in log
    saved = saved_manifest(result)["result"]["tracks"][0 if correction < 0 else -1]
    assert all(
        sum(r["end"] - r["start"] for r in read["omitted_ranges"]) == 47
        for read in saved["passes"]
    )


@pytest.mark.parametrize(
    "error", [DeviceErrorCode.READ_FAILED, DeviceErrorCode.TIMEOUT]
)
def test_inconclusive_probe_is_not_support(
    tmp_path: Path, error: DeviceErrorCode
) -> None:
    backend = EdgeBackend(47)
    backend.edge_error = error
    _, result = run(backend, tmp_path, overread=True)

    # The edge is not readable, so its samples are left out of the last file.
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.tracks[-1].passes[-1].edges[0].status == EdgeStatus.INCONCLUSIVE
    assert joined_audio(result) == backend.raw[: -47 * 4]
    assert all(
        sum(region.frames for region in read.omitted_ranges) == 47
        for read in result.tracks[-1].passes
    )


@pytest.mark.parametrize(
    "error",
    [
        DeviceErrorCode.INVALID_RESPONSE,
        DeviceErrorCode.PERMISSION_DENIED,
        DeviceErrorCode.MEDIA_CHANGED,
    ],
)
def test_invalid_or_fatal_probe_never_becomes_padding(
    tmp_path: Path, error: DeviceErrorCode
) -> None:
    backend = EdgeBackend(-47)
    backend.edge_error = error
    _, result = run(
        backend, tmp_path, overread=True, missing_samples=MissingSamples.PAD_SILENCE
    )
    assert result.phase == JobPhase.FAILED
    assert not result.tracks[0].output


def test_probe_audio_does_not_establish_secure_agreement(tmp_path: Path) -> None:
    backend = EdgeBackend(-47)
    backend.corrupt_once = True
    _, result = run(
        backend,
        tmp_path,
        overread=True,
        read_mode=ReadMode.SECURE,
        secure=SecureSettings(align_reads=False, use_c2=True),
    )
    assert result.phase == JobPhase.COMPLETED, result.failure
    with wave.open(str(result.tracks[0].output), "rb") as stream:
        assert stream.readframes(stream.getnframes()) == backend.raw[: 4 * 2352]
    # Each pass probes the edge, then acquires it independently. With C2, one
    # unflagged acquisition suffices, so the flagged probe is never the source.
    # Four-sector commands leave two-sector blocks, and the second block's
    # command repeats sectors -1 and 0 before it.
    assert backend.edge_reads == [(-1, 1), (-1, 2), (-1, 4)] * 2
    for read in result.tracks[0].passes:
        assert read.recovery.status == RecoveryStatus.C2_CLEAN
        assert read.recovery.read_commands == 3
        assert read.recovery.c2_marked_frames == 0


@pytest.mark.parametrize("correction", [-47, 47])
def test_secure_recovery_replaces_a_damaged_needed_edge_frame(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    correction: int,
) -> None:
    from support.overreading import EdgeConnection

    from openaudiocopy.devices.hardware.interfaces import AudioTransfer

    original = EdgeConnection.read_edge_audio
    attempts = 0
    target = -38 if correction < 0 else 8 * 588 + 5

    def read_edge(
        self: EdgeConnection,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        nonlocal attempts
        block = original(self, start, count, cancel, bypass_cache=bypass_cache, c2=c2)
        if not start * 588 <= target < (start + count) * 588:
            return block
        attempts += 1
        # First command is only a readability probe. Damage the next acquisition
        # inside the exact samples needed by the correction, and mark its C2 bit.
        if attempts != 2:
            return block
        assert c2
        sector, frame = divmod(target - start * 588, 588)
        byte = frame * 4
        damaged = bytearray(block.data)
        damaged[sector * 2646 + byte] ^= 0x55
        damaged[sector * 2646 + 2352 + byte // 8] |= 0x80 >> (byte % 8)
        return replace(block, data=bytes(damaged))

    monkeypatch.setattr(EdgeConnection, "read_edge_audio", read_edge)
    backend = EdgeBackend(correction)
    _, result = run(
        backend,
        tmp_path,
        overread=True,
        read_mode=ReadMode.SECURE,
        secure=SecureSettings(align_reads=False, use_c2=True),
    )
    assert result.phase == JobPhase.COMPLETED, result.failure
    actual = bytearray()
    for track in result.tracks:
        with wave.open(str(track.output), "rb") as stream:
            actual.extend(stream.readframes(stream.getnframes()))
    assert actual == backend.raw
    assert all(t.comparison == PassComparison.MATCH for t in result.tracks)
    assert attempts > 3


@pytest.mark.parametrize("correction", [-589, -588, -587, -1, 1, 587, 588, 589])
@pytest.mark.parametrize("block_sectors", [1, 4])
def test_secure_aligned_edges_match_independent_pcm(
    tmp_path: Path, correction: int, block_sectors: int
) -> None:
    backend = EdgeBackend(correction)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_declared_features(
        SecureSettings(align_reads=False, bypass_cache=True, use_c2=True)
    )
    settings = ExtractionSettings(
        read_sectors=SectorCount(block_sectors),
        read_offset_frames=SampleFrameOffset(correction),
        overread=True,
        use_accuraterip=False,
        read_mode=ReadMode.SECURE,
        secure=SecureSettings(align_reads=False, bypass_cache=True, use_c2=True),
    )
    plan = plan_for(drive, [1, 2], tmp_path, settings)
    result = ExtractionJob(plan, drive, token).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    rendered = bytearray()
    for track in result.tracks:
        assert track.output is not None
        with wave.open(str(track.output), "rb") as source:
            rendered.extend(source.readframes(source.getnframes()))
    assert rendered == backend.raw
    assert all(not track.missing_ranges for track in result.tracks)


class ProbeSession:
    def __init__(self) -> None:
        self.layout = disc_layout("probe", 0, 2)
        self.calls = []
        self.failures = 0
        self.bad_address = False

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        cancel.check()
        return ReadBlock("probe", start, bytes(count * 2352))

    def read_edge(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.calls.append(start)
        if self.failures:
            self.failures -= 1
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Transient")
        result = self.read(start, count, cancel)
        if self.bad_address:
            return replace(result, start=SectorAddress(start + 1))
        return result


def test_probe_retries_do_not_claim_fresh_audio() -> None:
    source = ProbeSession()
    source.failures = 2
    boundary = BoundaryReader(
        source, SampleRange(SampleFramePosition(0), SampleFramePosition(1176))
    )
    boundary.prepare(
        SampleRange(SampleFramePosition(-47), SampleFramePosition(47)),
        CancellationToken(),
    )
    assert source.calls == [-1, -1, -1]
    assert boundary.observations[0].status == EdgeStatus.READABLE
    block = boundary.read(SectorAddress(-1), SectorCount(1), CancellationToken())
    assert not block.fresh and block.acquisition_id is None


def test_wrong_address_probe_does_not_turn_into_padding() -> None:
    source = ProbeSession()
    source.bad_address = True
    boundary = BoundaryReader(
        source, SampleRange(SampleFramePosition(0), SampleFramePosition(1176))
    )
    with pytest.raises(DeviceError):
        boundary.prepare(
            SampleRange(SampleFramePosition(-47), SampleFramePosition(47)),
            CancellationToken(),
        )
    assert boundary.available.start == 0
    assert source.calls == [-1]


def test_huge_correction_has_bounded_probe_and_exact_padding_count() -> None:
    source = ProbeSession()
    boundary = BoundaryReader(
        source, SampleRange(SampleFramePosition(0), SampleFramePosition(1176))
    )
    requested = SampleRange(SampleFramePosition(-999999), SampleFramePosition(-998823))
    token = CancellationToken()
    boundary.prepare(requested, token)
    assert len(source.calls) == 75
    assert min(source.calls) == -75
    assert boundary.observations[0].status == EdgeStatus.INCONCLUSIVE
    blocks = tuple(
        read_samples(
            boundary,
            requested,
            boundary.available,
            "probe",
            SectorCount(4),
            token,
            missing=MissingSamples.PAD_SILENCE,
        )
    )
    assert sum(block.frames for block in blocks) == 1176
    assert not any(block.observed for block in blocks)
