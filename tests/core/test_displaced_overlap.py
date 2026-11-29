"""A coherent wrong-address majority cannot override a located earlier sector."""

import random
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.extraction.saved_audio import SavedAudio
from openaudiocopy.core.extraction.secure.agreement import ReadAgreement
from openaudiocopy.core.extraction.secure.alignment import (
    Anchor,
    align_read,
    displaced_overlap,
)
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive
from openaudiocopy.outputs.saved_audio import SavedAudioStore
from openaudiocopy.persistence.records import RecordCodec

PCM = random.Random(98531).randbytes(100 * 2352)
LAYOUT = DiscLayout(
    "displaced-overlap",
    (DiscTrack(1, SectorAddress(0), SectorAddress(100)),),
    SectorAddress(100),
)
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(100 * 588))
ANCHOR = Anchor(SampleFramePosition(10 * 588), PCM[10 * 2352 : 11 * 2352])
WANTED = SampleRange(SampleFramePosition(11 * 588), SampleFramePosition(17 * 588))
SETTINGS = SecureSettings(quality=RecoveryQuality.LOW, align_reads=False)


def original(number: int, shift_words: int = 0) -> ReadBlock:
    start = SectorAddress(10 - number % 2)
    first = start * 2352 - shift_words * 2
    return ReadBlock(
        media_id=LAYOUT.media_id,
        start=start,
        pcm=PCM[first : first + 10 * 2352],
        acquisition_id=number,
        fresh=True,
    )


def assess(blocks: list[ReadBlock]) -> ReadAgreement:
    token = CancellationToken()
    candidates = [
        candidate
        for block in blocks
        if (candidate := align_read(block, WANTED, None, 588, token)) is not None
    ]
    return check_recovery(
        blocks, candidates, WANTED, ANCHOR, token, align_reads=False
    ).agreement


@pytest.mark.parametrize("reverse", (False, True))
@pytest.mark.parametrize("shift_words", (2 * 3 * 588 + 74, 2 * 3 * 588 + 75))
def test_shifted_majority_needs_position_before_voting(
    reverse: bool, shift_words: int
) -> None:
    blocks = [original(i) for i in range(1, 3)] + [
        original(i, shift_words) for i in range(3, 10)
    ]
    if reverse:
        blocks.reverse()

    result = assess(blocks)

    assert result.pcm is None
    assert not result.confirmed
    assert result.unresolved

    # A larger nominal group does not settle which of two corroborated overlap
    # positions is correct. The test oracle knows the anchor is right; the
    # reader has no independent coordinate evidence that establishes that.
    blocks.extend(original(i) for i in range(10, 18))
    result = assess(blocks)

    assert result.pcm is None
    assert not result.confirmed
    assert result.ordering_conflicts == (
        SampleRange(SampleFramePosition(0), SampleFramePosition(WANTED.frames)),
    )


@pytest.mark.parametrize("shift_words", (74, 75))
def test_locatable_word_jitter_still_recovers_original_audio(shift_words: int) -> None:
    blocks = [original(i) for i in range(1, 8)] + [
        original(i, shift_words) for i in range(8, 15)
    ]

    result = assess(blocks)

    assert result.pcm == PCM[WANTED.start * 4 : WANTED.end * 4]


@pytest.mark.parametrize("fault", ("missing", "damaged", "flagged", "repeated"))
def test_overlap_without_unique_clean_displacement_does_not_reject_nominal_audio(
    fault: str,
) -> None:
    block = original(1)
    pcm = bytearray(block.pcm)
    first = (ANCHOR.start - block.start * 588) * 4
    flags = None
    if fault == "missing":
        pcm[first : first + len(ANCHOR.pcm)] = bytes(len(ANCHOR.pcm))
    elif fault == "damaged":
        pcm[first + 20] ^= 0x55
    else:
        pcm[first : first + len(ANCHOR.pcm)] = bytes(len(ANCHOR.pcm))
        offset = 8 * 2352
        pcm[offset : offset + len(ANCHOR.pcm)] = ANCHOR.pcm
        if fault == "flagged":
            flags = bytearray(len(pcm) // 4)
            flags[offset // 4 + 10] = 0xF
        else:
            pcm[offset + 2352 : offset + 4704] = ANCHOR.pcm
    block = replace(block, pcm=bytes(pcm), c2_masks=bytes(flags) if flags else None)

    assert not displaced_overlap(block, ANCHOR, CancellationToken())
    result = assess([replace(block, acquisition_id=i + 1) for i in range(6)])
    assert result.pcm == PCM[WANTED.start * 4 : WANTED.end * 4]


def test_nominal_match_is_not_invalidated_by_repeated_audio_elsewhere() -> None:
    block = original(1)
    pcm = bytearray(block.pcm)
    pcm[-2352:] = ANCHOR.pcm

    assert not displaced_overlap(
        replace(block, pcm=bytes(pcm)), ANCHOR, CancellationToken()
    )


def test_cancelled_overlap_search_stops() -> None:
    token = CancellationToken()
    token.cancel()

    with pytest.raises(JobCancelled):
        displaced_overlap(original(1, 3 * 1176 + 75), ANCHOR, token)


class ShiftedSession:
    def __init__(self, session: ReadSession) -> None:
        self.session = session
        self.layout = session.layout
        self.calls = 0
        self.shifted = False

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
        block = self.session.read(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        if not self.shifted:
            return block
        first = (start * 588 - 3 * 588 - 37) * 4
        return replace(block, pcm=PCM[first : first + len(block.pcm)])


def test_virtual_reader_does_not_publish_repeated_wrong_address_audio() -> None:
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    with drive.open(LAYOUT.media_id) as session:
        transport = ShiftedSession(session)
        reader = SecureReader(transport, drive.info, AVAILABLE, SETTINGS)
        accepted = reader.read(SectorAddress(10), SectorCount(1), CancellationToken())
        assert accepted.pcm == ANCHOR.pcm
        transport.shifted = True

        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(11), SectorCount(6), CancellationToken())

        assert reader.report.alignment_rejections
        assert reader.report.unresolved_ranges
        assert transport.calls == 2 + SETTINGS.quality.attempts


def test_cancel_resume_keeps_displaced_originals_and_the_spent_budget(
    tmp_path: Path,
) -> None:
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    plan = make_plan(drive.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    token = CancellationToken()
    with drive.open(LAYOUT.media_id) as session:
        transport = ShiftedSession(session)
        reader = SecureReader(
            transport,
            drive.info,
            AVAILABLE,
            SETTINGS,
            saved=store.reading(ReadPass.COPY, 1),
            observe=lambda event: token.cancel() if event.attempt == 5 else None,
        )
        reader.read(SectorAddress(10), SectorCount(1), token)
        transport.shifted = True
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(11), SectorCount(6), token)
        assert transport.calls == 7

    snapshot = store.snapshot()
    assert len(snapshot.attempts) == 1
    assert snapshot.attempts[0].attempts == 5
    assert len(snapshot.attempts[0].observations) == 5
    assert all(block.source.end <= WANTED.start for block in snapshot.blocks)

    token = CancellationToken()
    resumed = SavedAudioStore.reopen(snapshot, plan, token)
    with drive.open(LAYOUT.media_id) as session:
        transport = ShiftedSession(session)
        reader = SecureReader(
            transport,
            drive.info,
            AVAILABLE,
            SETTINGS,
            saved=resumed.reading(ReadPass.COPY, 1),
        )
        result = reader.read(SectorAddress(10), SectorCount(7), token)

        assert result.pcm == PCM[10 * 2352 : 17 * 2352]
        assert transport.calls == SETTINGS.quality.attempts - 5
        assert not resumed.snapshot().attempts


def test_extraction_keeps_wrong_address_audio_out_of_published_files(
    tmp_path: Path,
) -> None:
    layout = DiscLayout(
        "displaced-extraction",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(10)),
            DiscTrack(2, SectorAddress(10), SectorAddress(24)),
        ),
        SectorAddress(24),
    )
    drive = VirtualDrive(
        layout,
        MemoryPcm(PCM),
        faults=tuple(
            ReadFault(call, FaultKind.SHIFT, shift_frames=-3 * 588 - 37)
            # Four blocks per sweep, including the restricted disc-edge block.
            # The first block supplies correctly accepted preceding audio.
            for call in range(1, 100)
            if call not in (1, 5, 9)
        ),
    )
    plan = make_plan(
        drive.info,
        layout,
        [2],
        {},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(6),
            read_mode=ReadMode.SECURE,
            secure=SETTINGS,
            use_accuraterip=False,
            use_ctdb=False,
        ),
    )

    result = ExtractionJob(plan, drive, CancellationToken()).run()

    assert result.phase == JobPhase.FAILED
    assert not result.outputs
    assert not tuple(tmp_path.glob("*.wav"))
    assert result.saved_audio is not None
    store = SavedAudioStore(result.saved_audio).reading(ReadPass.COPY, 2)
    for block in result.saved_audio.blocks:
        for part in store.accepted_portions(block.source, CancellationToken()):
            assert part.pcm == PCM[part.start * 4 : (part.start + part.frames) * 4]

    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(result.saved_audio), SavedAudio)
    settings = replace(SETTINGS, quality=RecoveryQuality.MEDIUM)
    updated = replace(plan, settings=replace(plan.settings, secure=settings))
    retained = SavedAudioStore.reopen(snapshot, updated, CancellationToken())
    with drive.open(layout.media_id) as session:
        transport = ShiftedSession(session)
        transport.shifted = True
        reader = SecureReader(
            transport,
            drive.info,
            SampleRange(SampleFramePosition(0), SampleFramePosition(24 * 588)),
            settings,
            saved=retained.reading(ReadPass.COPY, 2),
        )
        with pytest.raises(SecureReadError):
            reader.prepare(
                SampleRange(
                    SampleFramePosition(10 * 588), SampleFramePosition(24 * 588)
                ),
                CancellationToken(),
                lambda _: None,
            )
        assert transport.calls > 0

    saved = retained.reading(ReadPass.COPY, 2)
    for block in retained.snapshot().blocks:
        for part in saved.accepted_portions(block.source, CancellationToken()):
            assert part.pcm == PCM[part.start * 4 : (part.start + part.frames) * 4]


@pytest.mark.parametrize("align", (False, True))
def test_displacement_survives_a_gap_and_resume_into_constant_audio(
    tmp_path: Path, align: bool
) -> None:
    class PlateauSession(ShiftedSession):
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
            if self.shifted and start >= 13:
                return replace(block, pcm=b"\x12\x34" * (len(block.pcm) // 2))
            return block

    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    settings = replace(SETTINGS, align_reads=align)
    plan = make_plan(
        drive.info,
        LAYOUT,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=settings),
    )
    store = SavedAudioStore.create(plan, tmp_path)
    token = CancellationToken()
    wanted = SampleRange(SampleFramePosition(11 * 588), SampleFramePosition(24 * 588))
    with drive.open(LAYOUT.media_id) as session:
        transport = PlateauSession(session)
        reader = SecureReader(
            transport,
            drive.info,
            AVAILABLE,
            settings,
            saved=store.reading(ReadPass.COPY, 1),
            block_sectors=SectorCount(6),
        )
        assert reader.read(SectorAddress(10), SectorCount(1), token).pcm == ANCHOR.pcm
        transport.shifted = True
        with pytest.raises(SecureReadError):
            reader.prepare(wanted, token, lambda _: None)

    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
    settings = replace(settings, quality=RecoveryQuality.MEDIUM)
    plan = replace(plan, settings=replace(plan.settings, secure=settings))
    store = SavedAudioStore.reopen(snapshot, plan, token)
    saved = store.reading(ReadPass.COPY, 1)
    with drive.open(LAYOUT.media_id) as session:
        transport = PlateauSession(session)
        transport.shifted = True
        reader = SecureReader(
            transport,
            drive.info,
            AVAILABLE,
            settings,
            saved=saved,
            block_sectors=SectorCount(6),
        )
        with pytest.raises(SecureReadError):
            reader.prepare(SampleRange(ANCHOR.start, wanted.end), token, lambda _: None)
    for part in saved.accepted_portions(wanted, token):
        assert part.pcm == PCM[part.start * 4 : (part.start + part.frames) * 4]
    assert any(
        pending.source.start >= 17 * 588
        and pending.observations
        and pending.position_disputed
        for pending in store.snapshot().attempts
    )


@pytest.mark.parametrize("reopen", [False, True])
def test_dispute_cannot_use_distant_flanks_after_partial_audio_is_withdrawn(
    tmp_path: Path, reopen: bool
) -> None:
    from openaudiocopy.core.extraction.samples import PcmBlock
    from openaudiocopy.core.extraction.saved_audio import ReadWork, UnresolvedRead

    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    plan = make_plan(drive.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    token = CancellationToken()
    saved = store.reading(ReadPass.TEST, 1)
    target = SampleRange(SampleFramePosition(20 * 588), SampleFramePosition(21 * 588))
    owner = SampleRange(SampleFramePosition(18 * 588), SampleFramePosition(23 * 588))
    saved.save_work(ReadWork(owner, 16), token)
    # Both distant flanks match every original. The immediately preceding
    # sector and the target each lack their final accepted frame.
    saved.save_confirmed(
        (
            PcmBlock(owner.start, PCM[18 * 2352 : 20 * 2352 - 4], observed=True),
            PcmBlock(target.start, PCM[20 * 2352 : 21 * 2352 - 4], observed=True),
            PcmBlock(target.end, PCM[21 * 2352 : 22 * 2352], observed=True),
        ),
        token,
    )
    originals = []
    for i in range(16):
        start = SectorAddress(17 + i % 2)
        data = bytearray(PCM[start * 2352 : 24 * 2352])
        data[(20 - start) * 2352 : (21 - start) * 2352] = PCM[50 * 2352 : 51 * 2352]
        originals.append(
            ReadBlock(
                LAYOUT.media_id, start, bytes(data), i + 1, True, bytes(len(data) // 4)
            )
        )
    saved.failed(
        UnresolvedRead(
            target,
            16,
            tuple(originals),
            (target,),
            recovering=True,
            position_disputed=True,
            check_after_reads=16,
        ),
        token,
    )

    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(session, drive.info, AVAILABLE, SETTINGS, saved=saved)
        if reopen:
            reader.check_saved_audio(target, token)
            codec = RecordCodec(SavedAudio)
            store = SavedAudioStore.reopen(
                codec.decode(codec.encode(store.snapshot()), SavedAudio), plan, token
            )
            saved = store.reading(ReadPass.TEST, 1)
            reader = SecureReader(session, drive.info, AVAILABLE, SETTINGS, saved=saved)
        with pytest.raises(SecureReadError):
            reader.prepare(target, token, lambda _: None)
    assert saved.accepted(SectorAddress(20), SectorCount(1), token) is None
    assert reader.report.attempts == 0
    assert saved.read_work() == (ReadWork(owner, 16),)


def test_large_displaced_packet_uses_guarded_children_within_its_allowance() -> None:
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    sizes: list[int] = []

    class PacketDrive(ShiftedSession):
        def read(
            self,
            start: SectorAddress,
            count: SectorCount,
            cancel: CancellationToken,
            *,
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> ReadBlock:
            if self.shifted:
                sizes.append(count)
            return super().read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)

    with drive.open(LAYOUT.media_id) as session:
        transport = PacketDrive(session)
        reader = SecureReader(transport, drive.info, AVAILABLE, SETTINGS)
        previous = reader.read(SectorAddress(19), SectorCount(1), CancellationToken())
        assert previous.pcm == PCM[19 * 2352 : 20 * 2352]
        transport.shifted = True
        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(20), SectorCount(62), CancellationToken())
    assert sizes[:2] == [64, 64]
    assert sizes[2] < 64
    assert len(sizes) <= SETTINGS.quality.attempts


def test_large_c2_damaged_packets_try_smaller_reads_at_the_last_anchor() -> None:
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    requests: list[tuple[int, int]] = []
    token = CancellationToken()
    settings = replace(SETTINGS, quality=RecoveryQuality.HIGH, use_c2=True)

    with drive.open(LAYOUT.media_id) as session:

        class LargePacketDamage:
            layout = LAYOUT

            def read(
                self,
                start: SectorAddress,
                count: SectorCount,
                cancel: CancellationToken,
                *,
                bypass_cache: bool = False,
                c2: bool = False,
            ) -> ReadBlock:
                block = session.read(start, count, cancel)
                requests.append((start, count))
                mask = bytes([15 if count == 64 else 0]) * (count * 588)
                return replace(block, c2_masks=mask)

        reader = SecureReader(
            LargePacketDamage(),
            replace(drive.info, supports_c2=True),
            AVAILABLE,
            settings,
        )
        reader.read(SectorAddress(19), SectorCount(1), token)
        del requests[:]
        audio = reader.read(SectorAddress(20), SectorCount(62), token)
    assert audio.pcm == PCM[20 * 2352 : 82 * 2352]
    assert requests[:2] == [(20, 64), (19, 64)]
    assert requests[2][0] < 20 and requests[2][1] < 64
    assert len(requests) <= settings.quality.attempts
