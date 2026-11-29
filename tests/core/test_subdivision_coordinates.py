"""An inherited shifted suffix cannot establish a new child's start position."""

import json
import random
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.extraction.saved_audio import (
    ReadWork,
    SavedAudio,
    UnresolvedRead,
)
from openaudiocopy.core.extraction.secure.alignment import Anchor, Candidate
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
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
    "subdivision-coordinates",
    (DiscTrack(1, SectorAddress(0), SectorAddress(30)),),
    SectorAddress(30),
)
PCM = random.Random(78102).randbytes(30 * 2352)
DRIVE = VirtualDrive(LAYOUT, MemoryPcm(PCM))
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(30 * 588))
SETTINGS = SecureSettings(quality=RecoveryQuality.HIGH, align_reads=False)


class SlippedParents:
    def __init__(
        self, native: ReadSession, words: int = 65, *, pcm: bytes = PCM
    ) -> None:
        self.native = native
        self.layout = native.layout
        self.words = words
        self.pcm = pcm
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
        block = self.native.read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)
        if count > 3:
            position = (
                (10 - start) * 1176 + 100 + (len(self.requests) - 1) % 8 * 100
            ) * 2
            data = self.pcm[
                start * 2352 : start * 2352 + len(block.pcm) + abs(self.words) * 2
            ]
            if self.words > 0:
                data = data[:position] + data[position + self.words * 2 :]
            else:
                data = (
                    data[:position]
                    + data[position : position - self.words * 2]
                    + data[position:]
                )
            return replace(block, pcm=data[: len(block.pcm)])
        return block


@pytest.mark.parametrize("words", [65, -65])
def test_subdivision_preserves_positions_across_parent_sample_slips(
    tmp_path: Path, words: int
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    with DRIVE.open(LAYOUT.media_id) as native:
        session = SlippedParents(native, words)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=store.reading(ReadPass.COPY, 1),
        )
        reader.prepare(
            SampleRange(SampleFramePosition(10 * 588), SampleFramePosition(12 * 588)),
            CancellationToken(),
            progress=lambda _: None,
        )
        result = reader.read(SectorAddress(10), SectorCount(2), CancellationToken())

    assert result.pcm == PCM[10 * 2352 : 12 * 2352]
    assert len(session.requests) <= SETTINGS.quality.attempts


@pytest.mark.parametrize(
    "quality,completes",
    ((RecoveryQuality.HIGH, False), (RecoveryQuality.EXTENDED, True)),
)
def test_inherited_silence_from_another_position_cannot_replace_audio(
    tmp_path: Path, quality: RecoveryQuality, completes: bool
) -> None:
    pcm = PCM[: 14 * 2352] + bytes(16 * 2352)
    drive = VirtualDrive(LAYOUT, MemoryPcm(pcm))
    plan = make_plan(drive.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    settings = replace(SETTINGS, quality=quality)
    wanted = SampleRange(SampleFramePosition(10 * 588), SampleFramePosition(14 * 588))
    saved = store.reading(ReadPass.COPY, 1)
    with drive.open(LAYOUT.media_id) as native:
        session = SlippedParents(native, words=3528, pcm=pcm)
        reader = SecureReader(
            session,
            drive.info,
            AVAILABLE,
            settings,
            saved=saved,
        )
        if completes:
            reader.prepare(wanted, CancellationToken(), progress=lambda _: None)
            result = reader.read(SectorAddress(10), SectorCount(4), CancellationToken())
            assert result.pcm == pcm[10 * 2352 : 14 * 2352]
        else:
            # Establishing four child starts needs more than one shared High
            # allowance. Exhaustion must never admit the inherited silent suffix.
            with pytest.raises(SecureReadError):
                reader.prepare(wanted, CancellationToken(), progress=lambda _: None)
            assert reader.report.unresolved_ranges
            assert len(session.requests) == settings.quality.attempts

    for part in saved.accepted_portions(wanted, CancellationToken()):
        assert part.pcm == pcm[part.start * 4 : (part.start + part.frames) * 4]
    assert len(session.requests) <= settings.quality.attempts


def test_without_previous_audio_new_child_reads_must_establish_its_start() -> None:
    wanted = SampleRange(SampleFramePosition(11 * 588), SampleFramePosition(12 * 588))
    blocks = []
    with DRIVE.open(LAYOUT.media_id) as native:
        session = SlippedParents(native)
        for _ in range(16):
            blocks.append(
                session.read(
                    SectorAddress(10),
                    SectorCount(4),
                    CancellationToken(),
                    bypass_cache=True,
                )
            )
        for additional in (0, 16, 17):
            while len(blocks) < 16 + additional:
                blocks.append(
                    session.read(
                        SectorAddress(11),
                        SectorCount(3),
                        CancellationToken(),
                        bypass_cache=True,
                    )
                )
            candidates = [
                Candidate(
                    block.pcm[(11 - block.start) * 2352 : (12 - block.start) * 2352]
                )
                for block in blocks
            ]
            result = check_recovery(
                blocks,
                candidates,
                wanted,
                None,
                CancellationToken(),
                align_reads=False,
                inherited_reads=16,
            )
            if additional < 17:
                assert result.agreement.pcm is None
            else:
                assert result.agreement.pcm == PCM[11 * 2352 : 12 * 2352]


@pytest.mark.parametrize("frame", [b"\x02\x00\x01\x00", b"\x01\x00\x01\x00"])
@pytest.mark.parametrize("with_anchor", [False, True])
def test_constant_inherited_audio_cannot_establish_its_own_position(
    frame: bytes,
    with_anchor: bool,
) -> None:
    wanted = SampleRange(SampleFramePosition(11 * 588), SampleFramePosition(12 * 588))
    blocks = [
        ReadBlock(
            media_id=LAYOUT.media_id,
            start=SectorAddress(10),
            pcm=frame * (3 * 588),
            acquisition_id=index + 1,
            fresh=True,
        )
        for index in range(16)
    ]
    result = check_recovery(
        blocks,
        [Candidate(frame * 588) for _ in blocks],
        wanted,
        Anchor(SampleFramePosition(10 * 588), PCM[10 * 2352 : 11 * 2352])
        if with_anchor
        else None,
        CancellationToken(),
        align_reads=False,
        inherited_reads=len(blocks),
    )
    assert result.agreement.pcm is None


def test_inherited_position_constraint_survives_restart(tmp_path: Path) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    cancel = CancellationToken()
    with DRIVE.open(LAYOUT.media_id) as native:
        session = SlippedParents(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=store.reading(ReadPass.COPY, 1),
            progress=lambda item: cancel.cancel() if item.attempt == 16 else None,
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(10), SectorCount(2), cancel)
    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
    assert [
        item.inherited_reads
        for item in sorted(snapshot.attempts, key=lambda item: item.source.start)
    ] == [0, 16]

    incomplete = json.loads(codec.encode(snapshot))
    del incomplete["fields"]["attempts"][1]["fields"]["inherited_reads"]
    with pytest.raises(ValueError, match="Invalid saved record"):
        codec.decode(json.dumps(incomplete), SavedAudio)

    resumed = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    with DRIVE.open(LAYOUT.media_id) as native:
        session = SlippedParents(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=resumed.reading(ReadPass.COPY, 1),
        )
        result = reader.read(SectorAddress(10), SectorCount(2), CancellationToken())
    assert result.pcm == PCM[10 * 2352 : 12 * 2352]
    assert not resumed.snapshot().attempts


def test_subdivision_cannot_republish_a_rejected_parent_partial(tmp_path: Path) -> None:
    source = SampleRange(SampleFramePosition(10 * 588), SampleFramePosition(18 * 588))
    token = CancellationToken()
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.TEST, 1)
    with DRIVE.open(LAYOUT.media_id) as native:
        damaged = SlippedParents(native)
        originals = []
        for index in range(16):
            start = SectorAddress(10 - index % 3)
            packet = damaged.read(start, SectorCount(10), token)
            pcm = bytearray(packet.pcm)
            for frame in range(source.start, source.start + 20):
                pcm[(frame - start * 588) * 4] ^= 64
            originals.append(replace(packet, pcm=bytes(pcm)))
        saved.save_work(ReadWork(source, 16), token)
        saved.failed(
            UnresolvedRead(
                source,
                16,
                tuple(originals),
                (source,),
                recovering=True,
                check_after_reads=16,
            ),
            token,
        )
        saved.save_confirmed(
            (
                PcmBlock(
                    source.start, PCM[source.start * 4 : (source.start + 20) * 4], True
                ),
            ),
            token,
        )
        reader = SecureReader(native, DRIVE.info, AVAILABLE, SETTINGS, saved=saved)
        reader.check_saved_audio(source, token)
        assert saved.accepted_portions(source, token) == ()
        assert all(a.rejected_originals == 16 for a in store.snapshot().attempts)

        reopened = SavedAudioStore.reopen(store.snapshot(), plan, token)
        saved = reopened.reading(ReadPass.TEST, 1)
        reader = SecureReader(native, DRIVE.info, AVAILABLE, SETTINGS, saved=saved)
        while saved.pending_checks(source):
            reader.check_saved_audio(source, token)
        assert saved.accepted_portions(source, token) == ()
        assert saved.read_work() == (ReadWork(source, 16),)


def _disputed_reads(shift: int) -> tuple[list[ReadBlock], SampleRange, Anchor]:
    start = 5 * 588
    wanted = SampleRange(SampleFramePosition(start), SampleFramePosition(start + 588))
    anchor = Anchor(
        SampleFramePosition(start - 588),
        PCM[(start - 588 + shift) * 4 : (start + shift) * 4],
    )
    originals = []
    for index in range(34):
        inherited = index < 16
        sector = 1 + index % 2 if inherited else 2 + index % 3
        samples = bytearray(PCM[sector * 2352 : 9 * 2352])
        masks = bytearray((9 - sector) * 588)
        if inherited:
            # The earlier commands shifted the lead-in and returned to the
            # original sample position at the boundary of the requested sector.
            first = (3 - sector) * 588
            last = (5 - sector) * 588
            samples[first * 4 : last * 4] = PCM[
                (3 * 588 + shift) * 4 : (start + shift) * 4
            ]
            masks[last + 31 : last + 43] = bytes([15]) * 12
        originals.append(
            ReadBlock(
                LAYOUT.media_id,
                SectorAddress(sector),
                bytes(samples),
                acquisition_id=index + 1,
                fresh=True,
                c2_masks=bytes(masks),
            )
        )

    return originals, wanted, anchor


@pytest.mark.parametrize("shift", [-64, -1, 0, 1, 64, 588])
def test_disputed_child_checks_inherited_and_new_placement_separately(
    shift: int,
) -> None:
    originals, wanted, anchor = _disputed_reads(shift)
    start = wanted.start
    result = check_recovery(
        originals,
        [],
        wanted,
        anchor,
        CancellationToken(),
        inherited_reads=16,
        position_disputed=True,
    )
    if shift:
        assert result.anchor_conflict
        assert result.agreement.ordering_conflicts
        assert not result.agreement.confirmed
    else:
        assert result.agreement.pcm == PCM[start * 4 : (start + 588) * 4]


@pytest.mark.parametrize("masked", [True, False])
def test_intervening_subdivisions_cannot_hide_competing_positions(masked: bool) -> None:
    originals, wanted, anchor = _disputed_reads(1)
    if masked:
        flagged = [
            replace(b, c2_masks=bytes([15]) * (len(b.pcm) // 4))
            for b in originals[16:24]
        ]
        groups = [*originals[:8], *flagged, *(originals[16:] * 2)[:32]]
        boundaries = (8, 16)
    else:
        groups = originals
        boundaries = (16, 20, 24, 28, 32)
    reads = [replace(b, acquisition_id=i + 1) for i, b in enumerate(groups)]
    result = check_recovery(
        reads,
        [],
        wanted,
        anchor,
        CancellationToken(),
        position_disputed=True,
        inherited_reads=len(reads),
        subdivision_reads=boundaries,
    )
    assert result.anchor_conflict
    assert not result.agreement.confirmed


def test_disputed_placement_survives_subdivision_and_resume(tmp_path: Path) -> None:
    originals, wanted, anchor = _disputed_reads(1)
    parent = SampleRange(anchor.start, wanted.end)
    token = CancellationToken()
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.TEST, 1)
    work = ReadWork(parent, 48)
    saved.save_work(work, token)
    saved.failed(
        UnresolvedRead(
            parent,
            48,
            tuple(originals),
            (parent,),
            recovering=True,
            position_disputed=True,
            inherited_reads=16,
            check_after_reads=len(originals),
        ),
        token,
    )
    start = SampleFramePosition(anchor.start - 588)
    saved.save_confirmed(
        (PcmBlock(start, PCM[(start + 1) * 4 : (anchor.start + 1) * 4], True),), token
    )
    codec = RecordCodec(SavedAudio)
    with DRIVE.open(LAYOUT.media_id) as session:
        for _ in range(2):
            reader = SecureReader(session, DRIVE.info, AVAILABLE, SETTINGS, saved=saved)
            reader.check_saved_audio(parent, token)
            snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
            assert all(a.subdivision_reads == (16, 34) for a in snapshot.attempts)
            store = SavedAudioStore.reopen(snapshot, plan, token)
            saved = store.reading(ReadPass.TEST, 1)
    assert not saved.pending_checks(parent)
    assert not saved.accepted_portions(wanted, token)
    assert saved.accepted_portions(parent, token) == (
        PcmBlock(anchor.start, anchor.pcm, True),
    )
    assert saved.read_work() == (work,)
