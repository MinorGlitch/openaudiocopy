"""Adversarial read-position faults and independent overlap expectations."""

import random
import struct
from collections.abc import Callable
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.extraction.secure.alignment import Anchor, align_read
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.extraction.secure.windows import ReadWindows
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import (
    RecoveryQuality,
    RecoveryStatus,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive

PCM = b"".join(
    struct.pack("<I", ((i + 1) * 0x9E3779B9) & 0xFFFFFFFF) for i in range(32 * 588)
)
LAYOUT = DiscLayout(
    "fragment-fixture",
    (DiscTrack(1, SectorAddress(0), SectorAddress(32)),),
    SectorAddress(32),
)
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(32 * 588))
LOW = SecureSettings(RecoveryQuality.LOW)


class TransformSession:
    def __init__(
        self,
        session: ReadSession,
        transform: Callable[[ReadBlock, int], ReadBlock],
    ) -> None:
        self.session, self.transform = session, transform
        self.layout = session.layout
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
        return self.transform(block, len(self.requests))


@pytest.mark.parametrize("from_end", [False, True])
def test_fresh_command_position_error_is_exposed_and_recovered(from_end: bool) -> None:
    def damage(block: ReadBlock, call: int) -> ReadBlock:
        pcm = bytearray(block.pcm)
        position = len(pcm) // 4 - 700 if from_end else 700
        pcm[position * 4] ^= 1  # Always the same position relative to a command edge.

        return replace(block, pcm=bytes(pcm))

    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))

    with drive.open(LAYOUT.media_id) as session:
        transport = TransformSession(session, damage)
        reader = SecureReader(transport, drive.info, AVAILABLE, LOW)
        token = CancellationToken()
        identical = [
            transport.read(SectorAddress(5), SectorCount(4), token) for _ in range(2)
        ]

        assert all(block.fresh for block in identical)
        assert identical[0].pcm == identical[1].pcm != PCM[5 * 2352 : 9 * 2352]

        transport.requests.clear()
        actual = reader.read(SectorAddress(5), SectorCount(4), CancellationToken())

        assert actual.pcm == PCM[5 * 2352 : 9 * 2352]
        assert reader.report.status == RecoveryStatus.RECOVERED
        assert reader.report.attempts == 16
        assert set(transport.requests) == {(5, 6), (4, 6), (3, 6)}
        assert transport.requests[:2] == [(5, 6), (4, 6)]
        assert not reader.report.boundary_limited_ranges


def test_boundary_limitation_is_confined_to_initial_sectors_and_reported() -> None:
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))

    with drive.open(LAYOUT.media_id) as session:
        transport = TransformSession(session, lambda block, call: block)
        reader = SecureReader(transport, drive.info, AVAILABLE, LOW)

        assert (
            reader.read(SectorAddress(0), SectorCount(12), CancellationToken()).pcm
            == PCM[: 12 * 2352]
        )
        assert transport.requests[:4] == [(0, 3), (0, 2), (1, 3), (0, 3)]
        assert reader.report.boundary_limited_ranges == (
            SampleRange(SampleFramePosition(0), SampleFramePosition(1176)),
        )


def test_varied_requests_cannot_turn_cached_overlapping_samples_into_fresh_reads() -> (
    None
):
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM), caches_audio=True)

    with drive.open(LAYOUT.media_id) as session:
        first = session.read(SectorAddress(5), SectorCount(2), CancellationToken())
        expanded = session.read(SectorAddress(4), SectorCount(3), CancellationToken())

        assert first.fresh and not expanded.fresh
        assert expanded.pcm == PCM[4 * 2352 : 7 * 2352]

    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(
            session, drive.info, AVAILABLE, replace(LOW, bypass_cache=False)
        )

        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(5), SectorCount(2), CancellationToken())

        assert reader.report.independent_reads == 1
        assert reader.report.nonfresh_reads == 15


@pytest.mark.parametrize("flagged", [False, True])
@pytest.mark.parametrize("damage_frame", [0, 63, 64, 300, 587])
@pytest.mark.parametrize("shift", [-588, -17, 0, 23, 588])
def test_damaged_overlap_fragments_recover_correct_requested_audio(
    flagged: bool,
    damage_frame: int,
    shift: int,
) -> None:
    def damage(block: ReadBlock, call: int) -> ReadBlock:
        if call <= 1:
            return block  # Establish the preceding accepted sector first.

        origin = block.start * 588 + shift
        pcm = bytearray(PCM[origin * 4 : origin * 4 + len(block.pcm)])
        flags = bytearray(len(pcm) // 4)
        # One damaged overlap sample per read must not prevent fragment
        # alignment. Vary its position so later reads do not establish a new,
        # contradictory majority over audio already returned by the first read.
        damaged = (damage_frame + call - 2) % 588
        position = 4 * 588 + damaged - origin

        assert 0 <= position < len(flags)

        if flagged:
            flags[position] = 0xF
        else:
            pcm[position * 4] ^= 1

        return replace(block, pcm=bytes(pcm), c2_masks=bytes(flags))

    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))

    with drive.open(LAYOUT.media_id) as session:
        transport = TransformSession(session, damage)
        reader = SecureReader(
            transport,
            drive.info,
            AVAILABLE,
            replace(LOW, align_reads=True, use_c2=True),
        )

        assert (
            reader.read(SectorAddress(4), SectorCount(1), CancellationToken()).pcm
            == PCM[4 * 2352 : 5 * 2352]
        )

        actual = reader.read(SectorAddress(5), SectorCount(2), CancellationToken())

        assert actual.pcm == PCM[5 * 2352 : 7 * 2352]
        # Every command after the initial C2 read has a partial overlap. The
        # clean payload can finish early once both it and its predecessor pass
        # the ordinary checks; report the commands actually needed.
        recovery_reads = len(transport.requests) - 1
        assert 6 <= recovery_reads < LOW.quality.attempts
        assert reader.report.attempts == len(transport.requests)
        assert reader.report.partial_overlap_reads == recovery_reads
        assert reader.report.shifted_reads == (recovery_reads if shift else 0)
        assert reader.report.alignment_rejections == 0
        assert reader.report.status == RecoveryStatus.RECOVERED


@pytest.mark.parametrize("shift", [-1, 1])
def test_conflicting_fragment_positions_do_not_guess_a_single_shift(shift: int) -> None:
    # An insertion/deletion in the anchor changes the offset midway through it.
    # The requested audio is intact but has a different offset from the prefix.
    split = 2 * 588 + 294
    raw = PCM[: split * 4] + PCM[(split + shift) * 4 : (6 * 588 + shift) * 4]
    block = ReadBlock("rift", SectorAddress(0), raw)
    anchor = Anchor(SampleFramePosition(2 * 588), PCM[2 * 2352 : 3 * 2352])
    wanted = SampleRange(SampleFramePosition(3 * 588), SampleFramePosition(5 * 588))

    assert align_read(block, wanted, anchor, 588, CancellationToken()) is None


def test_fragment_alignment_rejects_insufficient_clean_support() -> None:
    raw = bytearray(PCM[: 6 * 2352])

    for frame in range(0, 588, 64):
        raw[(2 * 588 + frame) * 4] ^= 1

    anchor = Anchor(SampleFramePosition(2 * 588), PCM[2 * 2352 : 3 * 2352])
    wanted = SampleRange(SampleFramePosition(3 * 588), SampleFramePosition(5 * 588))

    assert (
        align_read(
            ReadBlock("damaged", SectorAddress(0), bytes(raw)),
            wanted,
            anchor,
            588,
            CancellationToken(),
        )
        is None
    )


def test_random_shift_and_local_overlap_damage_preserve_known_audio() -> None:
    rng = random.Random(29017)
    anchor = Anchor(SampleFramePosition(4 * 588), PCM[4 * 2352 : 5 * 2352])
    wanted = SampleRange(SampleFramePosition(5 * 588), SampleFramePosition(8 * 588))

    for _ in range(200):
        shift = rng.randint(-588, 588)
        origin = 2 * 588 + shift
        raw = bytearray(PCM[origin * 4 : (origin + 7 * 588) * 4])
        flags = bytearray(len(raw) // 4)

        corrupt, flagged = rng.sample(range(588), 2)
        raw[(4 * 588 + corrupt - origin) * 4] ^= 1
        flags[4 * 588 + flagged - origin] = 0xF

        block = ReadBlock(
            "random-damage", SectorAddress(2), bytes(raw), c2_masks=bytes(flags)
        )

        actual = align_read(block, wanted, anchor, 588, CancellationToken())

        assert actual is not None
        assert actual.shift == -shift
        assert actual.partial_overlap
        assert actual.pcm == PCM[5 * 2352 : 8 * 2352]
        assert actual.c2 == bytes(3 * 588)


@pytest.mark.parametrize("maximum", [1, 4, 5, 6, 32, 75])
@pytest.mark.parametrize("align", [False, True])
def test_windows_respect_device_limits_and_audio_region(
    maximum: int, align: bool
) -> None:
    windows = ReadWindows(
        SectorAddress(10), SectorAddress(110), SectorCount(maximum), align
    )

    if align and maximum < 4:
        assert windows.payload_limit == 0

        return

    rng = random.Random(742)

    for _ in range(100):
        start = SectorAddress(rng.randrange(10, 110))
        amount = windows.block_size(start, 110 - start)
        candidates = windows.for_block(start, amount)

        assert candidates

        for candidate in candidates:
            assert 10 <= candidate.start <= start
            assert start + amount <= candidate.start + candidate.count <= 110
            assert 1 <= candidate.count <= maximum

        if start >= 10 + windows.left_guard + 2 and maximum >= (6 if align else 3):
            assert len({candidate.start for candidate in candidates}) == 3


def test_chunked_alignment_keeps_exact_pcm_under_small_device_limits() -> None:
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))

    with drive.open(LAYOUT.media_id) as session:
        transport = TransformSession(session, lambda block, call: block)
        reader = SecureReader(
            transport,
            replace(drive.info, max_read_sectors=SectorCount(6)),
            AVAILABLE,
            replace(LOW, align_reads=True),
        )

        assert (
            reader.read(SectorAddress(0), SectorCount(32), CancellationToken()).pcm
            == PCM
        )
        assert all(count <= 6 for _, count in transport.requests)
