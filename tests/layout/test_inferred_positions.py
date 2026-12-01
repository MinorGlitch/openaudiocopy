"""Sectors without a position frame are placed by the frames around them."""

from collections import OrderedDict
from dataclasses import replace

import pytest
from support.subchannel import QDisc, catalog_q, example, position_q, track

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.layout.detection import detect_layout
from openaudiocopy.core.layout.discovery import discover_layout
from openaudiocopy.core.layout.requirements import (
    unresolved_audio_layout,
    without_undetermined_gaps,
)
from openaudiocopy.core.layout.settings import GapMethod, GapSettings
from openaudiocopy.core.models.disc import DiscLayout, TrackIndex
from openaudiocopy.core.models.units import SectorAddress, SectorCount

# The example disc: track 1 from sector 3 with INDEX 02 at 25 and INDEX 03 at
# 60; track 2 from sector 100 with its pregap at 95 and INDEX 02 at 140.
FIRST_PREGAP_END = 2
TRACK_1_START = 3
TRACK_1_LAST = 94
PREGAP_START = 95
TRACK_2_START = 100
INDEX_2_OF_TRACK_2 = 140
LAST_SECTOR = 179


def disc_with_catalog_frames(*sectors: int, truth: DiscLayout | None = None) -> QDisc:
    source = QDisc(truth or example())
    source.filter = lambda address, packet: (
        catalog_q(address) if address in sectors else packet
    )
    return source


@pytest.mark.parametrize(
    "sector",
    [
        FIRST_PREGAP_END,
        TRACK_1_START,
        TRACK_1_START + 1,
        23,
        61,
        TRACK_1_LAST - 1,
        PREGAP_START + 1,
        TRACK_2_START - 1,
        TRACK_2_START,
        INDEX_2_OF_TRACK_2 - 2,
        INDEX_2_OF_TRACK_2 + 1,
        LAST_SECTOR,
    ],
)
def test_a_catalog_frame_away_from_a_boundary_leaves_the_layout_exact(
    sector: int,
) -> None:
    # Each of these sectors has a position frame of the same track and index
    # on both sides, or is fixed by the TOC.
    source = disc_with_catalog_frames(sector)

    result = discover_layout(source, CancellationToken())

    assert result.complete, result.issues
    assert result.layout == source.truth


@pytest.mark.parametrize(
    ("sector", "track_number", "index"),
    [
        # A pregap starts after the sector that gave no position.
        (
            PREGAP_START,
            2,
            TrackIndex(0, SectorAddress(PREGAP_START + 1), approximate=True),
        ),
        # A higher index starts at it.
        (25, 1, TrackIndex(2, SectorAddress(25), approximate=True)),
        # The sector before a boundary is as open as the one on it.
        (24, 1, TrackIndex(2, SectorAddress(24), approximate=True)),
        (
            INDEX_2_OF_TRACK_2,
            2,
            TrackIndex(2, SectorAddress(INDEX_2_OF_TRACK_2), approximate=True),
        ),
    ],
)
def test_a_catalog_frame_at_a_boundary_marks_only_that_index_approximate(
    sector: int, track_number: int, index: TrackIndex
) -> None:
    source = disc_with_catalog_frames(sector)

    result = discover_layout(source, CancellationToken())

    assert result.complete, result.issues
    found = result.layout.tracks[track_number - 1]
    expected = source.truth.tracks[track_number - 1]
    assert found.indices == tuple(
        index if item.number == index.number else item for item in expected.indices
    )
    other = result.layout.tracks[2 - track_number]
    assert other == source.truth.tracks[2 - track_number]


def test_a_doubtful_sector_before_a_pregap_is_counted_to_the_track_that_ends() -> None:
    # Sector 94 has no position, but 93 is still track 1 and 95 already the
    # pregap: only 94 is in doubt, and it is counted to track 1.
    source = disc_with_catalog_frames(TRACK_1_LAST)

    result = discover_layout(source, CancellationToken())

    assert result.complete, result.issues
    assert result.layout.tracks[1].indices[0] == TrackIndex(
        0, SectorAddress(PREGAP_START), approximate=True
    )


def test_two_sectors_without_a_position_on_a_boundary_stay_unknown() -> None:
    source = disc_with_catalog_frames(TRACK_1_LAST, PREGAP_START)

    result = discover_layout(source, CancellationToken())

    assert not result.layout.tracks[1].pregap_known
    assert [issue.track_number for issue in result.issues] == [2]
    # The first track's indices are found in the audio before those sectors.
    assert result.layout.tracks[0] == source.truth.tracks[0]


def test_a_track_that_follows_without_a_gap_gets_no_one_sector_pregap() -> None:
    gapless = DiscLayout(
        "gapless",
        (
            track(1, 3, 100, (0, 0), (1, 3)),
            track(2, 100, 180, (1, 100)),
        ),
        SectorAddress(180),
    )
    source = disc_with_catalog_frames(99, truth=gapless)

    result = discover_layout(source, CancellationToken())

    assert result.complete, result.issues
    assert result.layout == gapless


class OffsetDrive(QDisc):
    """Return each sector's Q with a constant displacement, as some drives do."""

    subchannel_batch_size = 25

    def __init__(self, delay: int) -> None:
        super().__init__(example())
        self.delay = delay

    def read_subchannel(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> bytes:
        cancel.check()
        packets = []
        for requested in range(start, start + count):
            address = requested - self.delay
            if 0 <= address < self.truth.lead_out:
                packets.append(self.packet(address))
            else:
                packets.append(bytes(96))
        return b"".join(packets)


@pytest.mark.parametrize("delay", [-3, -1, 1, 3])
def test_a_constant_q_offset_does_not_hide_the_first_or_last_track(
    delay: int,
) -> None:
    source = OffsetDrive(delay)

    result = detect_layout(
        source, CancellationToken(), settings=GapSettings(GapMethod.A)
    )

    assert result.complete, result.issues
    assert result.layout == source.truth


def test_the_data_coded_part_of_a_pregap_after_a_data_track_is_accepted() -> None:
    mixed = DiscLayout(
        "mixed-mode",
        (
            track(1, 0, 300, (1, 0), data=True),
            track(2, 300, 500, (0, 75), (1, 300)),
        ),
        SectorAddress(500),
    )

    class MixedMode(QDisc):
        def packet(self, address: int) -> bytes:
            packet = super().packet(address)
            if 75 <= address < 150:
                # The first second of the pregap keeps the data track's kind.
                return position_q(address, 2, 0, 300 - address, data=True)
            return packet

    source = MixedMode(mixed)

    result = discover_layout(source, CancellationToken())

    assert result.layout.tracks[1].pregap_known, result.issues
    assert result.layout.tracks[1].indices[0] == TrackIndex(0, SectorAddress(75))


def test_an_audio_frame_inside_a_data_track_is_still_rejected() -> None:
    mixed = DiscLayout(
        "mixed-mode",
        (
            track(1, 0, 300, (1, 0), data=True),
            track(2, 300, 500, (1, 300)),
        ),
        SectorAddress(500),
    )
    source = QDisc(mixed)
    source.layout = replace(
        source.layout,
        tracks=(replace(source.layout.tracks[0], kind=source.layout.tracks[1].kind),)
        + source.layout.tracks[1:],
    )

    result = discover_layout(source, CancellationToken())

    assert not result.layout.tracks[0].indices_complete


def test_an_open_gap_is_assumed_away_and_an_open_data_pregap_stays_unknown() -> None:
    layout = DiscLayout(
        "open-gaps",
        (
            track(1, 0, 100, (1, 0)),
            replace(track(2, 100, 400), pregap_known=False, indices_complete=False),
            replace(track(3, 400, 500, data=True), pregap_known=False),
        ),
        SectorAddress(500),
    )

    assumed = without_undetermined_gaps(layout, (1, 2, 3))

    first, second, third = assumed.tracks
    assert first == layout.tracks[0]
    assert second.gap_assumed and second.pregap_known and second.indices_complete
    assert second.pregap_start == second.start
    # The data track's pregap is where the audio before it ends. It is not
    # claimed to be known; only the end of that audio is assumed.
    assert third == replace(layout.tracks[2], data_boundary_assumed=True)
    assert not third.pregap_known and not third.gap_assumed
    assert not any(index.number == 0 for index in third.indices)
    assert unresolved_audio_layout(assumed, include_indices=True) == ()


def test_tracks_that_were_not_asked_for_keep_their_open_gap() -> None:
    layout = DiscLayout(
        "open-gaps",
        (
            track(1, 0, 100, (1, 0)),
            replace(track(2, 100, 200), pregap_known=False),
        ),
        SectorAddress(200),
    )

    assert without_undetermined_gaps(layout, (1,)) == layout


class BufferingDrive(QDisc):
    """Answer repeats from a buffer, and settle in the wrong place once.

    The first command that physically reads one sector returns, for all it
    reads, the Q of 43 sectors earlier: two turns of the disc back.
    """

    subchannel_batch_size = 25

    def __init__(self, truth: DiscLayout, misplaced_at: int) -> None:
        super().__init__(truth)
        self.misplaced_at = misplaced_at
        self.misplaced = False
        self.buffer: OrderedDict[int, bytes] = OrderedDict()
        self.commands: list[tuple[int, int]] = []

    def read_subchannel(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> bytes:
        cancel.check()
        self.commands.append((start, count))
        physical = [a for a in range(start, start + count) if a not in self.buffer]
        shift = 0
        if self.misplaced_at in physical and not self.misplaced:
            self.misplaced = True
            shift = -43

        for address in physical:
            self.buffer[address] = self.packet(address + shift)
            while len(self.buffer) > 200:
                self.buffer.popitem(last=False)
        return b"".join(
            self.buffer.get(address, self.packet(address))
            for address in range(start, start + count)
        )


def test_a_window_read_from_the_wrong_place_is_read_again_not_repeated() -> None:
    truth = DiscLayout(
        "long-tracks",
        (
            track(1, 0, 3000, (1, 0)),
            track(2, 3000, 6000, (0, 2850), (1, 3000)),
        ),
        SectorAddress(6000),
    )
    source = BufferingDrive(truth, misplaced_at=3000)

    result = detect_layout(
        source, CancellationToken(), settings=GapSettings(GapMethod.A)
    )

    assert source.misplaced
    assert result.complete, result.issues
    assert result.layout == truth
    # The retry was preceded by reading well away from the window.
    assert any(start < 1000 and start + count > 700 for start, count in source.commands)
