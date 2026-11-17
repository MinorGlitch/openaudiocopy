"""Shorter recovery requests retain earlier reads and their consumed budget."""

import random
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock, ReadRequest, ReadSession
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.measurements import ReadEffort
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import (
    ReadObservation,
    RecoveryQuality,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.saved_audio import SavedAudioStore

LAYOUT = DiscLayout(
    "ordering-subdivision",
    (DiscTrack(1, SectorAddress(0), SectorAddress(100)),),
    SectorAddress(100),
)
PCM = random.Random(51749).randbytes(100 * 2352)
DRIVE = VirtualDrive(LAYOUT, MemoryPcm(PCM))
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(100 * 588))
SETTINGS = SecureSettings(quality=RecoveryQuality.HIGH, align_reads=False)


class DamagedPackets:
    """Model a successful transfer with size-sensitive sample damage."""

    layout = LAYOUT

    def __init__(
        self,
        session: ReadSession,
        *,
        cached_small: bool = False,
        maximum: int = 6,
    ) -> None:
        self.session = session
        self.cached_small = cached_small
        self.maximum = maximum
        self.requests: list[tuple[int, int]] = []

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
        block = self.session.read(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        if count > self.maximum:
            return replace(
                block,
                pcm=random.Random(len(self.requests)).randbytes(len(block.pcm)),
            )
        if self.cached_small:
            return replace(block, fresh=False)
        return block


def test_rejected_ordering_uses_smaller_requests_without_losing_unknown_votes() -> None:
    observations: list[ReadObservation] = []
    with DRIVE.open(LAYOUT.media_id) as native:
        # Two one-sector children can each outvote the sixteen unknown parent
        # reads within one shared High allowance. Eight such children cannot.
        session = DamagedPackets(native, maximum=3)
        reader = SecureReader(
            session, DRIVE.info, AVAILABLE, SETTINGS, observe=observations.append
        )
        result = reader.read(SectorAddress(20), SectorCount(2), CancellationToken())

    assert result.pcm == PCM[20 * 2352 : 22 * 2352]
    assert reader.report.read_errors == 0
    assert reader.report.attempts == len(session.requests)
    assert reader.report.attempts <= SETTINGS.quality.attempts
    assert [count for _, count in session.requests[:16]] == [4] * 16
    assert session.requests[16][1] == 3

    # Sixteen new clean packets cannot outvote the sixteen unplaced originals.
    at_32 = [item for item in observations if item.attempt == 32]
    assert at_32 and all(not item.accepted for item in at_32)
    accepted = [item for item in observations if item.accepted]
    assert accepted and all(33 <= item.attempt <= 64 for item in accepted)
    assert all(item.independent_reads == item.attempt for item in accepted)


def test_cached_smaller_packets_cannot_resolve_ordering(tmp_path: Path) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    observations: list[ReadObservation] = []
    with DRIVE.open(LAYOUT.media_id) as native:
        session = DamagedPackets(native, cached_small=True)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            observe=observations.append,
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(SecureReadError):
            reader.prepare(
                SampleRange(
                    SampleFramePosition(20 * 588), SampleFramePosition(28 * 588)
                ),
                CancellationToken(),
                progress=lambda _: None,
            )

    assert len(session.requests) == 64
    assert reader.report.nonfresh_reads == 48
    assert sum(item.work.attempts for item in store.snapshot().work) == 64
    assert observations[-1].independent_reads == 16
    assert not any(item.accepted for item in observations)


def test_larger_ordering_tree_stops_with_retained_unknown_votes(tmp_path: Path) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.COPY, 1)
    wanted = SampleRange(SampleFramePosition(20 * 588), SampleFramePosition(28 * 588))
    observations: list[ReadObservation] = []
    with DRIVE.open(LAYOUT.media_id) as native:
        session = DamagedPackets(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=saved,
            observe=observations.append,
        )
        with pytest.raises(SecureReadError):
            reader.prepare(wanted, CancellationToken(), progress=lambda _: None)

    # Eight children cannot each acquire seventeen clean votes after sixteen
    # unknown parent reads within a single sixty-four-acquisition allowance.
    assert reader.report.attempts == len(session.requests) == 64
    assert reader.report.independent_reads == 64
    assert reader.report.unresolved_ranges
    assert not any(item.accepted for item in observations)
    assert not saved.accepted_ranges(wanted, CancellationToken())
    histories = store.snapshot().attempts
    assert histories and all(len(item.observations) >= 16 for item in histories)
    assert sum(item.work.attempts for item in store.snapshot().work) == 64


def test_cancelled_ordering_children_resume_with_original_reads(tmp_path: Path) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    cancel = CancellationToken()
    with DRIVE.open(LAYOUT.media_id) as native:
        session = DamagedPackets(native, maximum=3)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=store.reading(ReadPass.COPY, 1),
            progress=lambda _: cancel.cancel() if len(session.requests) == 17 else None,
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(20), SectorCount(2), cancel)

    snapshot = store.snapshot()
    assert sorted(item.attempts for item in snapshot.attempts) == [16, 17]
    assert sorted(item.source.frames // 588 for item in snapshot.attempts) == [1, 1]
    resumed = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    with DRIVE.open(LAYOUT.media_id) as native:
        session = DamagedPackets(native, maximum=3)
        retry = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=resumed.reading(ReadPass.COPY, 1),
        )
        result = retry.read(SectorAddress(20), SectorCount(2), CancellationToken())

    assert result.pcm == PCM[20 * 2352 : 22 * 2352]
    assert all(count <= 3 for _, count in session.requests)
    assert not resumed.snapshot().attempts


@pytest.mark.parametrize("checkpoint", [False, True])
def test_ordering_split_retains_uncompared_group_packets(
    tmp_path: Path, checkpoint: bool
) -> None:
    class GroupedPackets(DamagedPackets):
        group_read_limit = 8

        def read_group(
            self,
            requests: tuple[ReadRequest, ...],
            cancel: CancellationToken,
            *,
            before_read: Callable[[int], None],
            received: Callable[[int, ReadBlock], None],
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> None:
            for index, request in enumerate(requests):
                before_read(index)
                block = self.read(
                    request.start,
                    request.count,
                    cancel,
                    bypass_cache=bypass_cache,
                    c2=c2,
                )
                received(index, block)

    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    cancel = CancellationToken()
    work: list[ReadEffort] = []

    def observe(event: ReadObservation) -> None:
        if event.attempt == 16:
            cancel.cancel()
            cancel.check()

    with DRIVE.open(LAYOUT.media_id) as native:
        session = GroupedPackets(native, maximum=3)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=store.reading(ReadPass.COPY, 1),
            observe=observe,
            effort=work.append,
            checkpoint=(lambda *_: None) if checkpoint else None,
            block_sectors=SectorCount(2),
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(20), SectorCount(4), cancel)

    snapshot = store.snapshot()
    pending = sorted(snapshot.attempts, key=lambda item: item.source.start)
    assert [(item.source.frames // 588, item.attempts) for item in pending] == [
        (1, 16),
        (1, 16),
        (2, 2),
    ]
    assert [len(item.observations) for item in pending] == [16, 16, 2]
    assert reader.report.attempts == len(session.requests) == 18
    assert reader.report.requested_sectors == sum(n for _, n in session.requests) == 72
    assert reader.report.baseline_sectors == 16

    resumed = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    with DRIVE.open(LAYOUT.media_id) as native:
        session = GroupedPackets(native, maximum=3)
        retry = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=resumed.reading(ReadPass.COPY, 1),
            effort=work.append,
            block_sectors=SectorCount(2),
        )
        result = retry.read(SectorAddress(20), SectorCount(4), CancellationToken())

    assert result.pcm == PCM[20 * 2352 : 24 * 2352]
    assert retry.report.attempts == len(session.requests)
    assert retry.report.baseline_sectors == 0
    assert sum(item.requested_sectors for item in work) == (
        reader.report.requested_sectors + sum(count for _, count in session.requests)
    )
    assert not resumed.snapshot().attempts


@pytest.mark.parametrize("checkpoint", [False, True])
@pytest.mark.parametrize("cancel_point", ["progress", "unobserved", "observer"])
def test_cancellation_at_rejected_round_keeps_the_smaller_request_decision(
    tmp_path: Path, checkpoint: bool, cancel_point: str
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    cancel = CancellationToken()
    work: list[ReadEffort] = []

    def observe(event: ReadObservation) -> None:
        if cancel_point == "observer" and event.attempt == 16:
            cancel.cancel()
            cancel.check()

    with DRIVE.open(LAYOUT.media_id) as native:
        session = DamagedPackets(native, maximum=3)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=store.reading(ReadPass.COPY, 1),
            progress=lambda _: (
                cancel.cancel()
                if cancel_point != "observer" and len(session.requests) == 16
                else None
            ),
            observe=observe if cancel_point != "unobserved" else None,
            effort=work.append,
            checkpoint=(lambda *_: None) if checkpoint else None,
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(20), SectorCount(2), cancel)

    snapshot = store.snapshot()
    assert len(session.requests) == reader.report.attempts == 16
    assert sum(item.requested_sectors for item in work) == 64
    assert reader.report.requested_sectors == sum(n for _, n in session.requests) == 64
    assert reader.report.baseline_sectors == 8
    assert all(item.attempts == 16 for item in snapshot.attempts)
    assert all(len(item.observations) == 16 for item in snapshot.attempts)
    resumed = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    with DRIVE.open(LAYOUT.media_id) as native:
        session = DamagedPackets(native, maximum=3)
        retry = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=resumed.reading(ReadPass.COPY, 1),
            effort=work.append,
        )
        result = retry.read(SectorAddress(20), SectorCount(2), CancellationToken())

    assert result.pcm == PCM[20 * 2352 : 22 * 2352]
    assert all(count <= 3 for _, count in session.requests)
    assert retry.report.attempts == len(session.requests)
    assert retry.report.baseline_sectors == 0
    assert sum(item.requested_sectors for item in work) == (
        reader.report.requested_sectors + sum(count for _, count in session.requests)
    )
    assert not resumed.snapshot().attempts
