"""Bounded position acquisition with address, timing and monotonicity checks."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .edges import MIN_CD_LBA
from .interfaces import (
    DiscoveryPolicy,
    DiscoveryProgress,
    InconclusiveLayout,
    NoPositionFrame,
    PositionSource,
    SubchannelSession,
    WorkLimitReached,
)
from .subchannel import QPosition, decode_position, decode_q_position, extract_q

# At least nine of any ten frames on a disc carry a position; the others hold
# the catalog number or an ISRC. A position frame this close can stand in for
# a sector that has none.
REACH_SECTORS = 4

CATALOG_OR_ISRC_ADR = (2, 3)


def holds_catalog_or_isrc_frame(raw: bytes, address: int) -> bool:
    """Whether a sector's Q is the catalog-number or ISRC frame of that sector.

    Such a frame has no track, index or address. Its last byte continues the
    frame count of the absolute time, which is all that ties it to a sector:
    a frame the drive returned from another place seldom carries the same
    count.
    """
    packet = extract_q(raw)
    try:
        position = decode_q_position(packet)
    except ValueError:
        return False
    if position is not None or packet[0] & 15 not in CATALOG_OR_ISRC_ADR:
        return False

    frame = (address + 150) % 75
    return packet[9] == frame // 10 * 16 + frame % 10


class PositionReader:
    def __init__(
        self,
        session: SubchannelSession,
        cancel: CancellationToken,
        policy: DiscoveryPolicy,
        progress: Callable[[DiscoveryProgress], None] | None,
        clock: Callable[[], float],
        source: PositionSource | None = None,
    ) -> None:
        self.session = session
        self.cancel = cancel
        self.policy = policy
        self.progress = progress
        self.clock = clock
        self.deadline = clock() + policy.timeout_seconds
        self.queries = 0
        self.track_number = 0
        self.stage = ""
        self.index_number: int | None = None
        self.positions: dict[int, QPosition] = {}
        self.sectors_without_position: set[int] = set()
        self.source = source
        self._countdowns: dict[int, int] = {}

    def reset(self) -> None:
        self.positions.clear()
        self.sectors_without_position.clear()
        self._countdowns.clear()
        if self.source is not None:
            self.source.reset()

    def position(self, address: int, *, confirm: bool = False) -> QPosition:
        self.cancel.check()
        if address in self.sectors_without_position:
            raise NoPositionFrame(address)

        previous = self.positions.get(address)
        if previous is not None and not confirm:
            return previous
        if previous is None and confirm:
            previous = self.position(address)
        if confirm and self.policy.confirmations == 1 and previous is not None:
            return previous

        current = self._acquire(address, fresh=confirm)
        if previous is not None and current != previous:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                f"Conflicting position Q at sector {address}",
            )
        self._validate(current, address)
        if (
            confirm
            and self.policy.confirmations == 3
            and self._acquire(address, fresh=True) != current
        ):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                f"Conflicting position Q at sector {address}",
            )
        self.positions[address] = current
        return current

    def reread(self, address: int) -> QPosition | None:
        """Read again a sector that gave no position; None when it still gives none.

        A damaged frame may read correctly another time. A retrieval source
        makes the drive read the place anew; a plain session is only asked
        again. A catalog-number or ISRC frame is what the disc holds, so such
        a sector is not read again.
        """
        self.cancel.check()
        if address in self.sectors_without_position:
            return None

        try:
            current = self._acquire(address, reread=True)
            self._validate(current, address)
        except WorkLimitReached:
            raise
        except InconclusiveLayout:
            return None

        self.positions[address] = current
        return current

    def nearest(
        self, address: int, limit: int, *, confirm: bool = False
    ) -> tuple[int, QPosition]:
        """Return the closest position frame from a sector towards a limit.

        The limit is inclusive and may lie on either side. A sector without a
        usable position frame is passed over.
        """
        step = 1 if limit >= address else -1
        reach = min(REACH_SECTORS, abs(limit - address))

        for candidate in range(address, address + step * (reach + 1), step):
            try:
                return candidate, self.position(candidate, confirm=confirm)
            except WorkLimitReached:
                raise
            except InconclusiveLayout:
                continue
        raise InconclusiveLayout(f"No usable position Q near sector {address}")

    def _acquire(
        self, address: int, *, fresh: bool = False, reread: bool = False
    ) -> QPosition:
        reason = "No position Q packet"
        for _ in range(self.policy.attempts_per_sector):
            self.cancel.check()
            if self.queries >= self.policy.max_queries or self.clock() >= self.deadline:
                raise WorkLimitReached()
            self.queries += 1
            if self.progress is not None:
                self.progress(
                    DiscoveryProgress(
                        track_number=self.track_number,
                        stage=self.stage,
                        queries=self.queries,
                        index_number=self.index_number,
                    )
                )
            try:
                if self.source is not None and reread:
                    return self.source.reread(address)
                if self.source is not None:
                    return self.source.read(address, fresh=fresh)
                raw = self.session.read_subchannel(
                    SectorAddress(address), SectorCount(1), self.cancel
                )
            except NoPositionFrame:
                self.sectors_without_position.add(address)
                raise
            except DeviceError as error:
                if error.code not in (
                    DeviceErrorCode.READ_FAILED,
                    DeviceErrorCode.TIMEOUT,
                ):
                    raise
                reason = str(error)
                continue
            self.cancel.check()
            if self.clock() >= self.deadline:
                raise WorkLimitReached()
            if holds_catalog_or_isrc_frame(raw, address):
                self.sectors_without_position.add(address)
                raise NoPositionFrame(address)

            try:
                position = decode_position(raw)
            except ValueError as error:
                reason = str(error)
                continue
            if position is not None:
                if position.absolute != address:
                    reason = "Position Q addresses a different sector"
                    continue
                return position
        raise InconclusiveLayout(f"Sector {address}: {reason}")

    def _validate(self, position: QPosition, address: int) -> None:
        layout = self.session.layout
        track = next((t for t in layout.tracks if t.number == position.track), None)
        if track is None:
            raise InconclusiveLayout("Position Q track/type differs from the TOC")
        session = layout.session_for(track)
        members = tuple(
            item for item in layout.tracks if layout.session_for(item) == session
        )
        index = members.index(track)
        if position.kind != track.kind:
            # Between a data and an audio track, the first part of the pregap
            # is still recorded as the preceding track's kind.
            transition = (
                position.index == 0
                and index > 0
                and members[index - 1].kind == position.kind
            )
            if not transition:
                raise InconclusiveLayout("Position Q track/type differs from the TOC")
        lower = members[index - 1].start if index else MIN_CD_LBA
        if index == 0 and session.number > 1:
            lower = track.start
        if position.index == 0:
            valid = lower <= address < track.start
            relative = track.start - address
        else:
            valid = track.start <= address < track.end
            relative = address - track.start
        if position.index == 0:
            # Some discs end the countdown at zero, others at one. Absolute Q
            # places the sector; require one consistent convention per track.
            countdown = relative - position.relative
            timing_valid = (
                countdown in (0, 1)
                and self._countdowns.get(track.number, countdown) == countdown
            )
        else:
            timing_valid = position.relative == relative
        if not valid or not timing_valid:
            raise InconclusiveLayout("Position Q timing differs from the TOC")

        for known_address, known in self.positions.items():
            if (known_address < address and known.ordinal > position.ordinal) or (
                known_address > address and known.ordinal < position.ordinal
            ):
                raise DeviceError(
                    DeviceErrorCode.INVALID_RESPONSE,
                    "Position Q indices are not monotonic",
                )

        if position.index == 0:
            self._countdowns[track.number] = relative - position.relative
