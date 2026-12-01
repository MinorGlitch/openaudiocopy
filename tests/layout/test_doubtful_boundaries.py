"""One sector on a transition gives no position: which side, and what is reread."""

from collections import OrderedDict
from collections.abc import Callable

import pytest
from support.subchannel import (
    MethodDisc,
    QDisc,
    catalog_q,
    example,
    position_q,
    raw_packet,
    track,
)

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.layout.detection import detect_layout
from openaudiocopy.core.layout.discovery import discover_layout
from openaudiocopy.core.layout.observations import holds_catalog_or_isrc_frame
from openaudiocopy.core.layout.settings import GapAccuracy, GapMethod, GapSettings
from openaudiocopy.core.layout.subchannel import QPosition, decode_position
from openaudiocopy.core.models.disc import DiscLayout, TrackIndex
from openaudiocopy.core.models.units import SectorAddress, SectorCount

# Track 2 begins at sector 3000 and its pregap at 2850.
LONG_TRACKS = DiscLayout(
    "long-tracks",
    (
        track(1, 0, 3000, (1, 0)),
        track(2, 3000, 6000, (0, 2850), (1, 3000)),
    ),
    SectorAddress(6000),
)
PREGAP_START = 2850

# Before it reads the pregap boundary again, method A reads these sectors,
# which the search itself never visits.
READ_ELSEWHERE = range(450, 1050)

BUFFER_SECTORS = 200


def damaged(packet: bytes) -> bytes:
    changed = bytearray(packet)
    changed[95] ^= 0x40  # Last bit of the Q checksum.
    return bytes(changed)


class CachingDrive(QDisc):
    """Answer repeats from a buffer of the last sectors read from the disc.

    `on_disc` receives the sector, how many times the disc itself has been
    read there, and the frame the disc holds.
    """

    subchannel_batch_size = 25

    def __init__(self, on_disc: Callable[[int, int, bytes], bytes]) -> None:
        super().__init__(LONG_TRACKS)
        self.on_disc = on_disc
        self.buffer: OrderedDict[int, bytes] = OrderedDict()
        self.disc_reads: dict[int, int] = {}
        self.commands: list[range] = []

    def read_subchannel(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> bytes:
        cancel.check()
        self.commands.append(range(start, start + count))

        for address in range(start, start + count):
            if address in self.buffer:
                continue
            visit = self.disc_reads.get(address, 0) + 1
            self.disc_reads[address] = visit
            self.buffer[address] = self.on_disc(address, visit, self.packet(address))
            while len(self.buffer) > BUFFER_SECTORS:
                self.buffer.popitem(last=False)

        return b"".join(self.buffer[address] for address in range(start, start + count))

    def read_elsewhere(self) -> bool:
        return any(
            command.start in READ_ELSEWHERE or command.stop - 1 in READ_ELSEWHERE
            for command in self.commands
        )


@pytest.mark.parametrize("accuracy", tuple(GapAccuracy))
def test_a_frame_damaged_once_on_a_boundary_is_read_anew_and_placed_exactly(
    accuracy: GapAccuracy,
) -> None:
    def on_disc(address: int, visit: int, packet: bytes) -> bytes:
        if address == PREGAP_START and visit == 1:
            return damaged(packet)
        return packet

    source = CachingDrive(on_disc)

    result = detect_layout(
        source, CancellationToken(), settings=GapSettings(GapMethod.A, accuracy)
    )

    assert result.complete, result.issues
    assert result.layout == LONG_TRACKS
    # Asking again would have returned the buffered frame.
    assert source.read_elsewhere()
    assert source.disc_reads[PREGAP_START] >= 2


@pytest.mark.parametrize("accuracy", tuple(GapAccuracy))
def test_a_frame_that_stays_damaged_is_reread_then_placed_within_one_sector(
    accuracy: GapAccuracy,
) -> None:
    def on_disc(address: int, visit: int, packet: bytes) -> bytes:
        if address == PREGAP_START:
            return damaged(packet)
        return packet

    source = CachingDrive(on_disc)

    result = detect_layout(
        source, CancellationToken(), settings=GapSettings(GapMethod.A, accuracy)
    )

    assert result.complete, result.issues
    assert result.layout.tracks[1].indices == (
        TrackIndex(0, SectorAddress(PREGAP_START + 1), approximate=True),
        TrackIndex(1, SectorAddress(3000)),
    )
    assert source.read_elsewhere()
    assert source.disc_reads[PREGAP_START] >= 2


@pytest.mark.parametrize("accuracy", tuple(GapAccuracy))
def test_a_catalog_frame_on_a_boundary_is_not_read_again(
    accuracy: GapAccuracy,
) -> None:
    def on_disc(address: int, visit: int, packet: bytes) -> bytes:
        if address == PREGAP_START:
            return catalog_q(address)
        return packet

    source = CachingDrive(on_disc)

    result = detect_layout(
        source, CancellationToken(), settings=GapSettings(GapMethod.A, accuracy)
    )

    assert result.complete, result.issues
    assert result.layout.tracks[1].indices == (
        TrackIndex(0, SectorAddress(PREGAP_START + 1), approximate=True),
        TrackIndex(1, SectorAddress(3000)),
    )
    # That is what the disc holds: the drive is never sent elsewhere for it.
    assert not source.read_elsewhere()


def test_a_plain_session_asks_once_for_a_sector_that_holds_a_catalog_frame() -> None:
    source = QDisc(example())
    source.filter = lambda address, packet: (
        catalog_q(address) if address == 95 else packet
    )

    result = discover_layout(source, CancellationToken())

    assert result.complete, result.issues
    assert source.requests.count(SectorAddress(95)) == 1


def test_a_catalog_frame_is_recognised_only_with_the_frame_count_of_its_sector() -> (
    None
):
    assert holds_catalog_or_isrc_frame(catalog_q(95), 95)
    assert holds_catalog_or_isrc_frame(catalog_q(95, isrc=True), 95)
    # The same frame returned for another sector was read from elsewhere.
    assert not holds_catalog_or_isrc_frame(catalog_q(95), 96)
    assert not holds_catalog_or_isrc_frame(position_q(95, 2, 0, 5), 95)
    assert not holds_catalog_or_isrc_frame(damaged(catalog_q(95)), 95)
    without_mode = raw_packet(bytes(9) + bytes((0x20,)))
    assert not holds_catalog_or_isrc_frame(without_mode, 95)


GAPLESS = DiscLayout(
    "gapless",
    (
        track(1, 3, 100, (0, 0), (1, 3)),
        track(2, 100, 180, (1, 100)),
    ),
    SectorAddress(180),
)


class RepeatingDrive(MethodDisc):
    """A disc with catalog frames, as each retrieval method sees it.

    Raw subchannel returns the frames themselves. A current-position report
    comes from a position frame, so on such a sector the drive repeats the
    last position it read.
    """

    def __init__(self, truth: DiscLayout, *without_position: int) -> None:
        super().__init__(truth)
        self.without_position = without_position
        self.filter = lambda address, packet: (
            catalog_q(address) if address in without_position else packet
        )

    def read_position_samples(
        self,
        start: SectorAddress,
        end: SectorAddress,
        cancel: CancellationToken,
        *,
        play: bool,
    ) -> tuple[QPosition, ...]:
        cancel.check()
        self.calls.append((GapMethod.C if play else GapMethod.B, start, end))

        samples = []
        for address in range(start, end if play else start + 1):
            reported = address
            while reported in self.without_position:
                reported -= 1
            position = decode_position(self.packet(reported))
            assert position is not None
            samples.append(position)
        return tuple(samples)


METHODS = (GapMethod.A, GapMethod.B, GapMethod.C)


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("accuracy", tuple(GapAccuracy))
@pytest.mark.parametrize(
    ("sector", "track_number", "index"),
    [
        # A pregap starts after the sector whose position is never reported.
        (95, 2, TrackIndex(0, SectorAddress(96), approximate=True)),
        (94, 2, TrackIndex(0, SectorAddress(95), approximate=True)),
        # A higher index starts at it.
        (25, 1, TrackIndex(2, SectorAddress(25), approximate=True)),
        (24, 1, TrackIndex(2, SectorAddress(24), approximate=True)),
    ],
)
def test_every_method_places_an_unreported_boundary_sector_on_the_same_side(
    method: GapMethod,
    accuracy: GapAccuracy,
    sector: int,
    track_number: int,
    index: TrackIndex,
) -> None:
    source = RepeatingDrive(example(), sector)

    result = detect_layout(
        source, CancellationToken(), settings=GapSettings(method, accuracy)
    )

    assert result.complete, result.issues
    found = result.layout.tracks[track_number - 1]
    expected = source.truth.tracks[track_number - 1]
    assert found.indices == tuple(
        index if item.number == index.number else item for item in expected.indices
    )
    other = result.layout.tracks[2 - track_number]
    assert other == source.truth.tracks[2 - track_number]


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("accuracy", tuple(GapAccuracy))
def test_no_method_makes_a_pregap_of_the_unreported_sector_before_index_01(
    method: GapMethod, accuracy: GapAccuracy
) -> None:
    source = RepeatingDrive(GAPLESS, 99)

    result = detect_layout(
        source, CancellationToken(), settings=GapSettings(method, accuracy)
    )

    assert result.complete, result.issues
    assert result.layout == GAPLESS
