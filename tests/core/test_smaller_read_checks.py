"""Smaller commands get a useful share of the existing recovery quota."""

import random
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.extraction.saved_audio import (
    ReadWork,
    SavedAudio,
    UnresolvedRead,
)
from openaudiocopy.core.extraction.secure import checks
from openaudiocopy.core.extraction.secure.alignment import Anchor, Candidate
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.extraction.secure.reconstruction import Reconstruction
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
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
from openaudiocopy.persistence.records import RecordCodec

LAYOUT = DiscLayout(
    "small-command-recovery",
    (DiscTrack(1, SectorAddress(0), SectorAddress(30)),),
    SectorAddress(30),
)
PCM = random.Random(78102).randbytes(30 * 2352)
DRIVE = VirtualDrive(LAYOUT, MemoryPcm(PCM))
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(30 * 588))
SETTINGS = SecureSettings(quality=RecoveryQuality.HIGH, align_reads=False)


class ShortTransfers:
    def __init__(self, session: ReadSession, *, cached: tuple[int, ...] = ()) -> None:
        self.session = session
        self.layout = session.layout
        self.cached = cached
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
        call = len(self.requests)
        if count > 3:
            block = replace(
                block,
                pcm=random.Random(call + 98701).randbytes(len(block.pcm)),
            )
        return replace(block, fresh=False) if call in self.cached else block


@pytest.mark.parametrize("cached", [(), (17, 18)])
def test_smallest_requests_can_outvote_earlier_failures_without_extra_quota(
    cached: tuple[int, ...],
) -> None:
    observations: list[ReadObservation] = []
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ShortTransfers(native, cached=cached)
        reader = SecureReader(
            session, DRIVE.info, AVAILABLE, SETTINGS, observe=observations.append
        )
        result = reader.read(SectorAddress(10), SectorCount(2), CancellationToken())

    assert result.pcm == PCM[10 * 2352 : 12 * 2352]
    assert [count for _, count in session.requests[:16]] == [4] * 16
    assert session.requests[16][1] == 3
    assert all(item.attempt <= 64 for item in observations)
    accepted = [item for item in observations if item.accepted]
    assert accepted and all(item.independent_reads >= 33 for item in accepted)
    assert reader.report.nonfresh_reads == len(cached)
    assert reader.report.attempts == len(session.requests)
    assert reader.report.attempts <= SETTINGS.quality.attempts


def test_medium_refuses_when_new_reads_cannot_outvote_old_failures(
    tmp_path: Path,
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    wanted = SampleRange(SampleFramePosition(10 * 588), SampleFramePosition(12 * 588))
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ShortTransfers(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            replace(SETTINGS, quality=RecoveryQuality.MEDIUM),
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(SecureReadError):
            reader.prepare(wanted, CancellationToken(), lambda _: None)

    assert len(session.requests) == 32
    assert reader.report.unresolved_ranges


def test_interrupted_early_check_survives_saved_record_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    cancel = CancellationToken()
    original = checks.reconstruct

    def interrupt_check(
        blocks: list[ReadBlock],
        wanted: SampleRange,
        anchor: Anchor | None,
        required: int,
        token: CancellationToken,
        *,
        nominal_reads_from: int = 0,
        unplaced_starts: frozenset[int] = frozenset(),
        prepare_candidate: bool = False,
        output_conflicts: tuple[SampleRange, ...] = (),
    ) -> Reconstruction:
        if len(blocks) == 16 and wanted.frames < 2 * 588 and token is cancel:
            token.cancel()
            token.check()
        return original(
            blocks,
            wanted,
            anchor,
            required,
            token,
            nominal_reads_from=nominal_reads_from,
            unplaced_starts=unplaced_starts,
            prepare_candidate=prepare_candidate,
            output_conflicts=output_conflicts,
        )

    monkeypatch.setattr(checks, "reconstruct", interrupt_check)
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ShortTransfers(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(10), SectorCount(2), cancel)

    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
    pending = min(snapshot.attempts, key=lambda item: item.source.start)
    assert pending.check_after_reads == 16
    assert pending.rejected_rounds == 1
    assert len(pending.observations) == 16
    resumed = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    calls = []
    observations: list[ReadObservation] = []

    with DRIVE.open(LAYOUT.media_id) as native:
        session = ShortTransfers(native)

        def record_check(
            blocks: list[ReadBlock],
            wanted: SampleRange,
            anchor: Anchor | None,
            required: int,
            token: CancellationToken,
            *,
            nominal_reads_from: int = 0,
            unplaced_starts: frozenset[int] = frozenset(),
            prepare_candidate: bool = False,
            output_conflicts: tuple[SampleRange, ...] = (),
        ) -> Reconstruction:
            calls.append((len(blocks), len(session.requests)))
            return original(
                blocks,
                wanted,
                anchor,
                required,
                token,
                nominal_reads_from=nominal_reads_from,
                unplaced_starts=unplaced_starts,
                prepare_candidate=prepare_candidate,
                output_conflicts=output_conflicts,
            )

        monkeypatch.setattr(checks, "reconstruct", record_check)
        retry = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=resumed.reading(ReadPass.COPY, 1),
            observe=observations.append,
        )
        result = retry.read(SectorAddress(10), SectorCount(2), CancellationToken())

    assert calls[0] == (16, 0)
    assert session.requests[0][1] == 3
    assert result.pcm == PCM[10 * 2352 : 12 * 2352]
    assert observations[0].rejected_rounds == 2
    assert all(item.attempt <= 64 for item in observations)
    assert not resumed.snapshot().attempts
    assert sum(item.work.attempts for item in resumed.snapshot().work) <= 64


class DamagedSuffix(ShortTransfers):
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
        if len(self.requests) <= 16:
            first = max(0, (12 - start) * 2352)
            if first < len(block.pcm):
                block = replace(
                    block,
                    pcm=block.pcm[:first]
                    + random.Random(len(self.requests)).randbytes(
                        len(block.pcm) - first
                    ),
                )
        return block


def test_retained_parent_reads_resolve_clean_child_without_more_commands() -> None:
    observations: list[ReadObservation] = []
    with DRIVE.open(LAYOUT.media_id) as native:
        session = DamagedSuffix(native)
        reader = SecureReader(
            session, DRIVE.info, AVAILABLE, SETTINGS, observe=observations.append
        )
        result = reader.read(SectorAddress(10), SectorCount(3), CancellationToken())

    assert result.pcm == PCM[10 * 2352 : 13 * 2352]
    assert len(session.requests) > 16
    # The retained originals supply sectors10–11. The next command is for the
    # still-damaged right child, not a new acquisition of the already clean left.
    assert next(
        event for event in observations if event.attempt == 17
    ).source.start == (12 * 588)
    assert session.requests[16] == (11, 3)  # Includes the normal varied prefix.
    assert all(event.attempt <= 64 for event in observations)
    assert reader.report.attempts == len(session.requests)
    assert reader.report.attempts <= SETTINGS.quality.attempts


def test_immediate_splits_keep_parent_measurements() -> None:
    events: list[ReadObservation] = []
    cancel = CancellationToken()
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ShortTransfers(native, cached=(3, 4))

        def observe(event: ReadObservation) -> None:
            events.append(event)
            if event.attempt == 17:
                cancel.cancel()

        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            observe=observe,
            clock=lambda: float(len(session.requests)),
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(10), SectorCount(5), cancel)

    event = events[-1]
    assert event.attempt == 17
    assert event.source.frames == 588
    assert event.nonfresh_reads == reader.report.nonfresh_reads == 2
    assert event.elapsed_seconds == 17
    assert event.independent_reads == 15


def test_first_traversal_checks_inherited_positions_before_visiting_later_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.COPY, 1)
    wanted = SampleRange(SampleFramePosition(10 * 588), SampleFramePosition(18 * 588))
    child_checks = []
    original = SecureReader._check_recovery

    with DRIVE.open(LAYOUT.media_id) as native:
        session = ShortTransfers(native)

        def record_check(
            self: SecureReader,
            observations: list[ReadBlock],
            candidates: list[Candidate],
            source: SampleRange,
            anchor: Anchor | None,
            cancel: CancellationToken,
            *,
            inherited_reads: int,
        ) -> Reconstruction:
            if source.start < 14 * 588 and source.frames < 4 * 588:
                child_checks.append(len(session.requests))
            return original(
                self,
                observations,
                candidates,
                source,
                anchor,
                cancel,
                inherited_reads=inherited_reads,
            )

        monkeypatch.setattr(SecureReader, "_check_recovery", record_check)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=saved,
            block_sectors=SectorCount(4),
        )
        with pytest.raises(SecureReadError):
            reader.prepare(wanted, CancellationToken(), lambda _: None)

    assert child_checks and min(child_checks) == 16
    assert sum(item.work.attempts for item in store.snapshot().work) == len(
        session.requests
    )
    for part in saved.accepted_portions(wanted, CancellationToken()):
        assert part.pcm == PCM[part.start * 4 : (part.start + part.frames) * 4]


def test_partial_c2_holes_recover_with_smaller_commands(tmp_path: Path) -> None:
    # The drive reports a few bad frames on long reads. All short reads return
    # authored audio, but the broad command alone cannot establish those frames.
    limit = 32
    layout = DiscLayout(
        "striped-c2",
        (DiscTrack(1, SectorAddress(0), SectorAddress(64)),),
        SectorAddress(64),
    )
    pcm = random.Random(390).randbytes(64 * 2352)
    drive = VirtualDrive(layout, MemoryPcm(pcm))
    info = replace(drive.info, max_read_sectors=SectorCount(limit), supports_c2=True)
    settings = replace(SETTINGS, use_c2=True)
    plan = make_plan(info, layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.TEST, 1)
    token = CancellationToken()
    first = 17
    wanted = SampleRange(
        SampleFramePosition(first * 588), SampleFramePosition((first + limit - 2) * 588)
    )
    requests: list[int] = []

    with drive.open(layout.media_id) as native:

        class StripErrors:
            layout = drive.layout

            def read(
                self,
                start: SectorAddress,
                count: SectorCount,
                cancel: CancellationToken,
                *,
                bypass_cache: bool = False,
                c2: bool = False,
            ) -> ReadBlock:
                block = native.read(
                    start, count, cancel, bypass_cache=bypass_cache, c2=c2
                )
                requests.append(count)
                masks = bytearray(count * 588)
                for sector in range(start, start + count):
                    if sector >= first and (sector - first + 2) % 11 == 0 and count > 9:
                        offset = (sector - start) * 588 + 31
                        masks[offset : offset + 12] = bytes([15]) * 12
                return replace(block, c2_masks=bytes(masks))

        reader = SecureReader(
            StripErrors(),
            info,
            SampleRange(SampleFramePosition(0), SampleFramePosition(64 * 588)),
            settings,
            saved=saved,
        )
        reader.read(SectorAddress(first - 1), SectorCount(1), token)
        requests.clear()
        reader.prepare(wanted, token, lambda _: None)
        accepted = saved.accepted_portions(wanted, token)

    assert (
        b"".join(part.pcm for part in accepted)
        == pcm[wanted.start * 4 : wanted.end * 4]
    )
    assert requests[0] > 9 >= min(requests)
    assert len(requests) < settings.quality.attempts


def test_pending_partial_c2_split_survives_interrupted_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    info = replace(DRIVE.info, supports_c2=True)
    plan = make_plan(info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.TEST, 1)
    token = CancellationToken()
    start = SectorAddress(10)
    count = SectorCount(8)
    source = SampleRange(SampleFramePosition(10 * 588), SampleFramePosition(18 * 588))
    packets = []
    for index in range(16):
        sector = SectorAddress(start - index % 3)
        pcm = PCM[sector * 2352 : (sector + 10) * 2352]
        masks = bytearray(10 * 588)
        masks[(14 - sector) * 588 + 17] = 15
        packets.append(
            ReadBlock(LAYOUT.media_id, sector, pcm, index + 1, True, bytes(masks))
        )
    saved.save_work(ReadWork(source, 16), token)
    saved.failed(
        UnresolvedRead(
            source, 16, tuple(packets), (source,), recovering=True, check_after_reads=16
        ),
        token,
    )
    settings = replace(SETTINGS, quality=RecoveryQuality.MEDIUM, use_c2=True)

    with DRIVE.open(LAYOUT.media_id) as native:
        reader = SecureReader(native, info, AVAILABLE, settings, saved=saved)
        with monkeypatch.context() as patch:
            patch.setattr(saved, "subdivide", _interrupt_split)
            with pytest.raises(JobCancelled):
                reader.check_saved_audio(source, token)
        assert saved.pending_checks(source) == (source,)
        assert saved.read_work() == (ReadWork(source, 16),)

        reopened = SavedAudioStore.reopen(store.snapshot(), plan, token)
        saved = reopened.reading(ReadPass.TEST, 1)
        reader = SecureReader(native, info, AVAILABLE, settings, saved=saved)
        reader.check_saved_audio(source, token)
        assert len(reopened.snapshot().attempts) == 2
        assert saved.read_work() == (ReadWork(source, 16),)
        assert saved.accepted(start, count, token) is None


def _interrupt_split(*args: object, **kwargs: object) -> None:
    raise JobCancelled()
