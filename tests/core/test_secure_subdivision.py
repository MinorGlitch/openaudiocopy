"""Smaller acquisitions retain the original range's quota and original reads."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadBlock
from openaudiocopy.core.extraction.saved_audio import ReadWork, UnresolvedRead
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.extraction.speed_policy import RecoverySpeedPolicy
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.measurements import ReadEffort
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import (
    ReadObservation,
    RecoveryQuality,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.devices.virtual import GeneratedPcm, VirtualDrive
from openaudiocopy.outputs.saved_audio import SavedAudioStore

LAYOUT = DiscLayout(
    "subdivision",
    (DiscTrack(1, SectorAddress(0), SectorAddress(100)),),
    SectorAddress(100),
)
SOURCE = GeneratedPcm()
DRIVE = VirtualDrive(LAYOUT, SOURCE)
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(100 * 588))
WANTED = SampleRange(SampleFramePosition(20 * 588), SampleFramePosition(28 * 588))
SETTINGS = SecureSettings(quality=RecoveryQuality.LOW, align_reads=False)


class SizeLimitedSession:
    layout = LAYOUT

    def __init__(self, maximum: int = 3) -> None:
        self.maximum = maximum
        self.requests: list[tuple[int, int]] = []
        self.before: Callable[[int, CancellationToken], None] | None = None
        self.error = DeviceErrorCode.READ_FAILED

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.requests.append((start, count))
        if self.before is not None:
            self.before(len(self.requests), cancel)
        cancel.check()
        if count > self.maximum:
            raise DeviceError(self.error, "Packet exceeds the readable interval")
        return ReadBlock(
            LAYOUT.media_id,
            start,
            SOURCE.read(
                SampleFramePosition(start * 588), SampleFrameCount(count * 588)
            ),
            acquisition_id=len(self.requests),
            fresh=True,
            c2_masks=bytes(count * 588) if c2 else None,
        )


def test_smaller_reads_recover_exact_audio_without_resetting_attempts() -> None:
    session = SizeLimitedSession()
    work: list[ReadEffort] = []
    accepted: list[tuple[int, int]] = []
    reader = SecureReader(
        session,
        DRIVE.info,
        AVAILABLE,
        replace(SETTINGS, quality=RecoveryQuality.HIGH),
        effort=work.append,
        observe=lambda event: (
            accepted.append((event.attempt, event.independent_reads))
            if event.accepted
            else None
        ),
    )
    result = reader.read(SectorAddress(20), SectorCount(8), CancellationToken())

    assert result.pcm == SOURCE.read(WANTED.start, SampleFrameCount(WANTED.frames))
    assert reader.report.attempts == len(session.requests) <= 64
    assert reader.report.requested_sectors == sum(
        count for _, count in session.requests
    )
    assert (
        sum(item.requested_sectors for item in work) == reader.report.requested_sectors
    )
    assert reader.report.baseline_sectors == sum(item.baseline_sectors for item in work)
    assert reader.report.baseline_sectors == 2 * 10
    assert accepted and all(attempt <= 64 and reads >= 6 for attempt, reads in accepted)
    assert session.requests[:4] == [(20, 10), (19, 6), (18, 4), (20, 3)]


@pytest.mark.parametrize("nested", (False, True))
def test_child_control_counts_include_parent_cached_reads_and_elapsed_work(
    nested: bool,
) -> None:
    cached_child = 7 if nested else 6

    class Session(SizeLimitedSession):
        def read(
            self,
            start: SectorAddress,
            count: SectorCount,
            cancel: CancellationToken,
            *,
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> ReadBlock:
            block = super().read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)
            attempt = len(self.requests)
            if attempt == 5 or (nested and attempt == 6):
                raise DeviceError(DeviceErrorCode.READ_FAILED, "Transient read error")
            if attempt == 2:
                pcm = bytearray(block.pcm)
                pcm[(22 - start) * 588 * 4] ^= 0x55
                return replace(block, pcm=bytes(pcm))
            if attempt in (3, 4, cached_child):
                return replace(block, fresh=False)
            return block

    session = Session(maximum=64)
    token = CancellationToken()
    policy = RecoverySpeedPolicy(4224, (176, 484, 1936, 3872, 4224))
    observations: list[ReadObservation] = []
    requested_at: list[int] = []

    def observe(value: ReadObservation) -> None:
        observations.append(value)
        request = policy.observe(value)
        if request is not None:
            requested_at.append(value.attempt)
            policy.applied(request, request.expected_kbps)
        if value.attempt == cached_child:
            token.cancel()

    reader = SecureReader(
        session,
        DRIVE.info,
        AVAILABLE,
        SETTINGS,
        observe=observe,
        clock=lambda: float(len(session.requests)),
    )
    with pytest.raises(JobCancelled):
        reader.read(SectorAddress(20), SectorCount(8), token)
    policy.finish()

    child = observations[-1]
    assert child.source.frames < WANTED.frames
    assert child.nonfresh_reads == reader.report.nonfresh_reads == 3
    assert child.read_errors == reader.report.read_errors == (2 if nested else 1)
    assert child.independent_reads == 2
    assert child.elapsed_seconds == cached_child
    assert cached_child not in requested_at
    assert sum(item.elapsed_seconds for item in policy.evaluations) == cached_child - 2


@pytest.mark.parametrize("checkpoint", (False, True))
@pytest.mark.parametrize("after", (1, 4, 18))
def test_cancel_resume_keeps_shared_work_and_child_evidence(
    tmp_path: Path, checkpoint: bool, after: int
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    session = SizeLimitedSession()
    token = CancellationToken()
    reader = SecureReader(
        session,
        DRIVE.info,
        AVAILABLE,
        replace(SETTINGS, quality=RecoveryQuality.HIGH),
        saved=store.reading(ReadPass.COPY, 1),
        progress=lambda _: token.cancel() if len(session.requests) == after else None,
        checkpoint=(lambda *_: None) if checkpoint else None,
    )
    with pytest.raises(JobCancelled):
        reader.read(SectorAddress(20), SectorCount(8), token)
    snapshot = store.snapshot()
    assert snapshot.attempts
    assert all(item.attempts > 0 for item in snapshot.attempts)
    assert reader.report.attempts == len(session.requests) == after
    original_bounds = {item.source for item in snapshot.attempts}

    resumed = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    second = SizeLimitedSession()
    retry = SecureReader(
        second,
        DRIVE.info,
        AVAILABLE,
        replace(SETTINGS, quality=RecoveryQuality.HIGH),
        saved=resumed.reading(ReadPass.COPY, 1),
    )
    result = retry.read(SectorAddress(20), SectorCount(8), CancellationToken())
    assert result.pcm == SOURCE.read(WANTED.start, SampleFrameCount(WANTED.frames))
    assert not resumed.snapshot().attempts
    assert reader.report.baseline_sectors + retry.report.baseline_sectors == 20
    assert all(block.source.frames <= 588 for block in resumed.snapshot().blocks)
    assert original_bounds
    total = len(session.requests) + len(second.requests)
    assert total <= RecoveryQuality.HIGH.attempts
    assert sum(item.work.attempts for item in resumed.snapshot().work) == total


def test_exhausted_shared_work_preserves_all_descendant_histories(
    tmp_path: Path,
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    session = SizeLimitedSession(maximum=0)
    reader = SecureReader(
        session,
        DRIVE.info,
        AVAILABLE,
        SETTINGS,
        saved=store.reading(ReadPass.COPY, 1),
    )
    with pytest.raises(SecureReadError):
        reader.prepare(WANTED, CancellationToken(), progress=lambda _: None)
    attempts = sorted(store.snapshot().attempts, key=lambda item: item.source.start)
    assert attempts and all(0 < item.attempts <= 16 for item in attempts)
    assert attempts[0].source.start == WANTED.start
    assert attempts[-1].source.end == WANTED.end
    assert all(
        left.source.end == right.source.start
        for left, right in zip(attempts, attempts[1:], strict=False)
    )
    assert sum(item.work.attempts for item in store.snapshot().work) == 16
    assert len(session.requests) == reader.report.attempts == 16
    assert not any(item.observations for item in attempts)


@pytest.mark.parametrize(
    "error",
    (
        DeviceErrorCode.MEDIA_CHANGED,
        DeviceErrorCode.INVALID_RESPONSE,
        DeviceErrorCode.BUSY,
    ),
)
def test_fatal_failure_never_subdivides(error: DeviceErrorCode) -> None:
    session = SizeLimitedSession()
    session.error = error
    reader = SecureReader(session, DRIVE.info, AVAILABLE, SETTINGS)
    with pytest.raises(DeviceError) as raised:
        reader.read(SectorAddress(20), SectorCount(8), CancellationToken())
    assert raised.value.code == error
    assert len(session.requests) == 1


def test_saved_split_shares_raw_packets_and_publishes_all_children(
    tmp_path: Path,
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    reading = store.reading(ReadPass.COPY, 1)
    token = CancellationToken()
    packet = SizeLimitedSession(64).read(SectorAddress(19), SectorCount(10), token)
    reading.save_work(ReadWork(source=WANTED, attempts=5), token)
    reading.failed(
        UnresolvedRead(WANTED, 5, (packet,), (WANTED,), recovering=True), token
    )
    previous = store.snapshot()
    children = (
        SampleRange(WANTED.start, SampleFramePosition(24 * 588)),
        SampleRange(SampleFramePosition(24 * 588), WANTED.end),
    )
    snapshots = []
    store.changed = lambda: snapshots.append(store.snapshot())
    reading.subdivide(WANTED, children, token)

    assert len(snapshots) == 1
    current = snapshots[0]
    assert current.size == previous.size
    assert tuple(item.source for item in current.attempts) == children
    for item in current.attempts:
        assert item.attempts == 5 and not item.assessed
        assert item.observations is previous.attempts[0].observations


def test_restored_parent_ids_do_not_reject_new_session_reads(tmp_path: Path) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    reading = store.reading(ReadPass.COPY, 1)
    token = CancellationToken()
    packets = tuple(
        SizeLimitedSession(64).read(SectorAddress(20 - shift), SectorCount(10), token)
        for shift in range(3)
    )
    reading.save_work(ReadWork(source=WANTED, attempts=3), token)
    reading.failed(
        UnresolvedRead(WANTED, 3, packets, (WANTED,), recovering=True), token
    )
    restored = SavedAudioStore.reopen(store.snapshot(), plan, token)
    session = SizeLimitedSession()
    reader = SecureReader(
        session,
        DRIVE.info,
        AVAILABLE,
        replace(SETTINGS, quality=RecoveryQuality.HIGH),
        saved=restored.reading(ReadPass.COPY, 1),
    )
    result = reader.read(SectorAddress(20), SectorCount(8), token)
    assert result.pcm == SOURCE.read(WANTED.start, SampleFrameCount(WANTED.frames))
    assert reader.report.nonfresh_reads == 0
    assert reader.report.attempts + 3 <= RecoveryQuality.HIGH.attempts


def test_subdivision_respects_c2_and_overlap() -> None:
    session = SizeLimitedSession(maximum=6)
    reader = SecureReader(
        session,
        DRIVE.info,
        AVAILABLE,
        replace(SETTINGS, quality=RecoveryQuality.HIGH, align_reads=True, use_c2=True),
    )
    result = reader.read(SectorAddress(20), SectorCount(8), CancellationToken())
    assert result.pcm == SOURCE.read(WANTED.start, SampleFrameCount(WANTED.frames))
    assert reader.report.read_errors and not reader.report.unresolved_ranges
    assert reader.report.attempts <= RecoveryQuality.HIGH.attempts
