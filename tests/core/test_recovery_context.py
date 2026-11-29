"""Recovery retains command variation while acquiring context around the audio."""

import random
from dataclasses import replace
from pathlib import Path

import pytest
from core import test_subdivision_coordinates as coordinates

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadSession,
)
from openaudiocopy.core.extraction.saved_audio import SavedAudio
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.extraction.secure.windows import ReadWindows
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import (
    RecoveryProgress,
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
    "recovery-context",
    (DiscTrack(1, SectorAddress(0), SectorAddress(24)),),
    SectorAddress(24),
)
PCM = random.Random(801372).randbytes(24 * 2352)
DRIVE = VirtualDrive(LAYOUT, MemoryPcm(PCM))
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(24 * 588))
START = SectorAddress(8)
END = 9 * 588


class TailDamage:
    def __init__(
        self,
        session: ReadSession,
        *,
        calls: int = 0,
        omission: bool = False,
        cached: bool = False,
    ) -> None:
        self.session = session
        self.layout = session.layout
        self.calls = calls
        self.omission = omission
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
        self.calls += 1
        self.requests.append((start, count))
        block = self.session.read(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        pcm = bytearray(block.pcm)
        if self.omission:
            if self.calls % 3 == 1:
                first = (END - 6 - start * 588) * 4
                pcm[first:] = pcm[first + 4 :] + bytes(4)
        else:
            # Each frame has ten or eleven intact originals by read16. Without
            # following context, the command ending here cannot place its tail.
            for frame in range(END - 18 + self.calls % 3, END, 3):
                pcm[(frame - start * 588) * 4 + 2] ^= 0x55
        if self.cached and self.calls > 3:
            return replace(block, pcm=bytes(pcm), fresh=False, acquisition_id=None)
        return replace(block, pcm=bytes(pcm))


@pytest.mark.parametrize("align", [False, True])
@pytest.mark.parametrize("omission", [False, True])
def test_recovery_context_resolves_tail_damage_with_the_same_quota(
    align: bool, omission: bool
) -> None:
    settings = SecureSettings(quality=RecoveryQuality.MEDIUM, align_reads=align)
    with DRIVE.open(LAYOUT.media_id) as native:
        session = TailDamage(native, omission=omission)
        reader = SecureReader(session, DRIVE.info, AVAILABLE, settings)
        result = reader.read(START, SectorCount(1), CancellationToken())

    assert result.pcm == PCM[START * 2352 : (START + 1) * 2352]
    attempts = 32 if not align and not omission else 16
    assert session.calls == reader.report.attempts == attempts
    assert reader.report.independent_reads == attempts
    assert reader.report.requested_sectors == sum(
        count for _, count in session.requests
    )
    windows = ReadWindows(SectorAddress(0), LAYOUT.lead_out, SectorCount(64), align)
    ordinary = [
        (item.start, item.count) for item in windows.for_block(START, SectorCount(1))
    ]
    assert session.requests[:3] == ordinary
    assert reader.report.baseline_sectors == sum(
        count for _, count in ordinary[: settings.clean_reads]
    )
    assert session.requests[:16] == [ordinary[i % len(ordinary)] for i in range(16)]
    contextual = session.requests[19::4]
    if attempts > 16:
        assert len({start for start, _ in contextual}) == 3
        assert len({start + count for start, count in contextual}) == 3
    assert all(
        start < START and start + count > START + 1 for start, count in contextual
    )
    assert all(
        request == ordinary[index % len(ordinary)]
        for index, request in enumerate(session.requests)
        if (index + 1) % 4
    )


def test_tail_fixture_requires_following_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ReadWindows, "for_recovery", ReadWindows.for_block)
    with DRIVE.open(LAYOUT.media_id) as native:
        session = TailDamage(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SecureSettings(quality=RecoveryQuality.MEDIUM, align_reads=False),
        )
        with pytest.raises(SecureReadError):
            reader.read(START, SectorCount(1), CancellationToken())
    assert session.calls == reader.report.attempts == 32


def test_recovery_context_keeps_originals_and_spent_attempts_on_resume(
    tmp_path: Path,
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    settings = SecureSettings(quality=RecoveryQuality.MEDIUM, align_reads=False)
    cancel = CancellationToken()

    def stop(event: RecoveryProgress) -> None:
        if event.attempt == 20:
            cancel.cancel()

    with DRIVE.open(LAYOUT.media_id) as native:
        session = TailDamage(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            settings,
            progress=stop,
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(JobCancelled):
            reader.read(START, SectorCount(1), cancel)

    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
    assert snapshot.attempts[0].attempts == len(snapshot.attempts[0].observations) == 20
    assert snapshot.attempts[0].needs_following_context
    originals = snapshot.attempts[0].observations
    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    saved = reopened.reading(ReadPass.COPY, 1)
    checkpoints = []
    reopened.changed = lambda: checkpoints.append(reopened.snapshot())
    with DRIVE.open(LAYOUT.media_id) as native:
        session = TailDamage(native, calls=20)
        retry = SecureReader(session, DRIVE.info, AVAILABLE, settings, saved=saved)
        result = retry.read(START, SectorCount(1), CancellationToken())

    assert result.pcm == PCM[START * 2352 : (START + 1) * 2352]
    assert session.calls == 32
    assert retry.report.attempts == retry.report.independent_reads == 12
    assert retry.report.baseline_sectors == 0
    assert all(start + count > START + 1 for start, count in session.requests[3::4])
    assert not reopened.snapshot().attempts
    assert all(
        attempt.observations[:20] == originals
        for state in checkpoints
        for attempt in state.attempts
    )


def test_context_does_not_make_cached_repeats_independent() -> None:
    with DRIVE.open(LAYOUT.media_id) as native:
        session = TailDamage(native, cached=True)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SecureSettings(quality=RecoveryQuality.LOW, align_reads=False),
        )
        with pytest.raises(SecureReadError):
            reader.read(START, SectorCount(1), CancellationToken())

    assert session.calls == reader.report.attempts == 16
    assert reader.report.independent_reads == 3
    assert reader.report.nonfresh_reads == 13


@pytest.mark.parametrize("restart", [False, True])
def test_two_context_windows_rotate_across_cancellation_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: bool
) -> None:
    # Exercise the scheduler with two contextual choices. Ordinary window
    # geometry and boundary restrictions are checked independently below.
    original = ReadWindows.for_recovery
    monkeypatch.setattr(
        ReadWindows,
        "for_recovery",
        lambda self, start, count: original(self, start, count)[:2],
    )
    settings = SecureSettings(quality=RecoveryQuality.MEDIUM, align_reads=False)
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    cancel = CancellationToken()
    requests = []
    result = None

    with DRIVE.open(LAYOUT.media_id) as native:
        session = TailDamage(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            settings,
            saved=store.reading(ReadPass.COPY, 1),
            progress=lambda event: (
                cancel.cancel() if restart and event.attempt == 22 else None
            ),
        )
        if restart:
            with pytest.raises(JobCancelled):
                reader.read(START, SectorCount(1), cancel)
        else:
            result = reader.read(START, SectorCount(1), cancel)
        requests.extend(session.requests)

    if restart:
        snapshot = store.snapshot()
        assert snapshot.attempts[0].needs_following_context
        reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
        with DRIVE.open(LAYOUT.media_id) as native:
            session = TailDamage(native, calls=22)
            reader = SecureReader(
                session,
                DRIVE.info,
                AVAILABLE,
                settings,
                saved=reopened.reading(ReadPass.COPY, 1),
            )
            result = reader.read(START, SectorCount(1), CancellationToken())
            requests.extend(session.requests)

    assert result is not None
    assert result.pcm == PCM[START * 2352 : (START + 1) * 2352]
    assert len(requests) == 32
    assert requests[19::4] == [(6, 6), (5, 6), (6, 6), (5, 6)]


@pytest.mark.parametrize("restart", [False, True])
def test_failed_added_context_falls_back_without_resetting_the_quota(
    tmp_path: Path, restart: bool
) -> None:
    class ContextLimit(TailDamage):
        def read(
            self,
            start: SectorAddress,
            count: SectorCount,
            cancel: CancellationToken,
            *,
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> ReadBlock:
            if count > 3:
                self.calls += 1
                self.requests.append((start, count))
                raise DeviceError(DeviceErrorCode.READ_FAILED, "Transfer too large")
            if self.calls < 16:
                return super().read(
                    start, count, cancel, bypass_cache=bypass_cache, c2=c2
                )
            self.calls += 1
            self.requests.append((start, count))
            return self.session.read(
                start, count, cancel, bypass_cache=bypass_cache, c2=c2
            )

    settings = SecureSettings(quality=RecoveryQuality.MEDIUM, align_reads=False)
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    cancel = CancellationToken()

    def stop(event: RecoveryProgress) -> None:
        if restart and event.attempt == 20:
            cancel.cancel()

    with DRIVE.open(LAYOUT.media_id) as native:
        session = ContextLimit(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            settings,
            progress=stop,
            saved=store.reading(ReadPass.COPY, 1),
        )
        if restart:
            with pytest.raises(JobCancelled):
                reader.read(START, SectorCount(1), cancel)
        else:
            result = reader.read(START, SectorCount(1), cancel)
            assert result.pcm == PCM[START * 2352 : (START + 1) * 2352]
            assert reader.report.attempts == 32

    assert session.requests[19][1] == 6
    if restart:
        snapshot = store.snapshot()
        assert snapshot.attempts[0].attempts == 20
        assert len(snapshot.attempts[0].observations) == 19
        reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
        with DRIVE.open(LAYOUT.media_id) as native:
            session = ContextLimit(native, calls=20)
            reader = SecureReader(
                session,
                DRIVE.info,
                AVAILABLE,
                settings,
                saved=reopened.reading(ReadPass.COPY, 1),
            )
            result = reader.read(START, SectorCount(1), CancellationToken())
        assert result.pcm == PCM[START * 2352 : (START + 1) * 2352]
        assert reader.report.attempts == 12
        following = session.requests
    else:
        following = session.requests[20:]

    assert session.calls == 32
    assert len(following) == 12
    assert all(count == 3 for _, count in following)


@pytest.mark.parametrize(
    "sectors,maximum_clean,slipped_words,completes",
    [
        *((2, maximum, words, True) for maximum in (3, 4, 6) for words in (65, -65)),
        (4, 3, 65, True),
        (4, 4, -65, False),
        # Each partly missing sector earns a share of the existing owner budget.
        # This case completes at the 64th acquisition.
        (8, 6, 65, True),
        (16, 6, -65, False),
    ],
)
def test_context_keeps_small_requests_available_after_ordering_subdivision(
    tmp_path: Path,
    sectors: int,
    maximum_clean: int,
    slipped_words: int,
    completes: bool,
) -> None:
    class SizeSensitiveAudio(coordinates.SlippedParents):
        def read(
            self,
            start: SectorAddress,
            count: SectorCount,
            cancel: CancellationToken,
            *,
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> ReadBlock:
            if count > maximum_clean:
                return super().read(
                    start, count, cancel, bypass_cache=bypass_cache, c2=c2
                )
            self.requests.append((start, count))
            return self.native.read(
                start, count, cancel, bypass_cache=bypass_cache, c2=c2
            )

    wanted = SampleRange(
        SampleFramePosition(10 * 588), SampleFramePosition((10 + sectors) * 588)
    )
    plan = make_plan(coordinates.DRIVE.info, coordinates.LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.COPY, 1)
    observations = []
    with coordinates.DRIVE.open(coordinates.LAYOUT.media_id) as native:
        session = SizeSensitiveAudio(native, slipped_words)
        reader = SecureReader(
            session,
            coordinates.DRIVE.info,
            coordinates.AVAILABLE,
            coordinates.SETTINGS,
            observe=observations.append,
            saved=saved,
        )
        if completes:
            reader.prepare(wanted, CancellationToken(), progress=lambda _: None)
            result = reader.read(
                SectorAddress(10), SectorCount(sectors), CancellationToken()
            )
            assert result.pcm == coordinates.PCM[10 * 2352 : (10 + sectors) * 2352]
        else:
            # Larger descendants share sixty-four acquisitions. Keeping smaller
            # commands available must not create additional quotas or votes.
            with pytest.raises(SecureReadError):
                reader.prepare(wanted, CancellationToken(), progress=lambda _: None)
            assert reader.report.unresolved_ranges
            assert reader.report.attempts == coordinates.SETTINGS.quality.attempts
            assert store.snapshot().attempts

    for part in saved.accepted_portions(wanted, CancellationToken()):
        assert (
            part.pcm == coordinates.PCM[part.start * 4 : (part.start + part.frames) * 4]
        )
    assert reader.report.attempts <= coordinates.SETTINGS.quality.attempts
    (owner,) = store.snapshot().work
    assert owner.work.source == wanted
    assert owner.work.attempts == len(session.requests)
    if maximum_clean == 3:
        assert all(count == 3 for _, count in session.requests[16:])
    assert reader.report.read_errors == 0
    assert reader.report.attempts == len(session.requests)
    assert reader.report.requested_sectors == sum(n for _, n in session.requests)
    assert all(item.attempt <= 64 for item in observations)
    assert all(
        item.independent_reads >= 6
        for item in observations
        if item.accepted and item.recovering
    )


@pytest.mark.parametrize("align", [False, True])
@pytest.mark.parametrize("maximum", [1, 3, 4, 5, 6, 8, 32, 64])
def test_recovery_windows_obey_bounds_and_keep_available_variation(
    maximum: int, align: bool
) -> None:
    windows = ReadWindows(
        SectorAddress(10), SectorAddress(60), SectorCount(maximum), align
    )
    if not windows.payload_limit:
        return
    for start in range(10, 60):
        count = windows.block_size(SectorAddress(start), 60 - start)
        ordinary = windows.for_block(SectorAddress(start), count)
        recovery = windows.for_recovery(SectorAddress(start), count)
        for item in recovery:
            assert 10 <= item.start <= start
            assert start + count <= item.start + item.count <= 60
            assert 1 <= item.count <= maximum
        assert len({item.start for item in recovery}) >= len(
            {item.start for item in ordinary}
        )
        assert len({item.start + item.count for item in recovery}) >= len(
            {item.start + item.count for item in ordinary}
        )


def test_large_parent_keeps_normal_windows_until_subdivision_makes_room() -> None:
    windows = ReadWindows(SectorAddress(0), SectorAddress(200), SectorCount(64), False)
    assert windows.for_recovery(
        SectorAddress(20), SectorCount(62)
    ) == windows.for_block(SectorAddress(20), SectorCount(62))
    child = windows.for_recovery(SectorAddress(20), SectorCount(31))
    assert [(item.start, item.count) for item in child] == [
        (18, 36),
        (17, 36),
        (16, 36),
    ]
    assert all(item.start + item.count > 51 for item in child)
