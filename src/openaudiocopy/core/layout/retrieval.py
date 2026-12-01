"""Calibrated position acquisition, separate from gap/index search.

Method A searches requested-sector coordinates; B/C search reported positions.
A measured INDEX01 correction aligns those positions with the TOC. Q timing is
validated without inventing track/index values for invalid packets.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .edges import MIN_CD_LBA
from .interfaces import (
    DiscoveryPolicy,
    InconclusiveLayout,
    NoPositionFrame,
    PositionSession,
    SubchannelSession,
    WorkLimitReached,
)
from .intervals import playback_bounds, session_bounds
from .observations import holds_catalog_or_isrc_frame
from .raw_positions import AddressCorrection, decode_window
from .settings import GapMethod
from .subchannel import QPosition

logger = logging.getLogger(__name__)

# A drive answers a repeated request from its buffer, including a window it
# read from the wrong place after a seek. Reading this much elsewhere first
# makes it seek to the window and read it again.
DISPLACEMENT_SECTORS = 600


class Retrieval:
    def __init__(
        self,
        session: SubchannelSession,
        method: GapMethod,
        cancel: CancellationToken,
        policy: DiscoveryPolicy,
        *,
        clock: Callable[[], float] = time.monotonic,
        deadline: float | None = None,
        first_pregap: bool = False,
    ) -> None:
        self.session = session
        self.method = method
        self.first_pregap = first_pregap
        self.cancel = cancel
        self.policy = policy
        self.clock = clock
        self.deadline = (
            deadline if deadline is not None else clock() + policy.timeout_seconds
        )
        self.queries = 0
        self.correction = 0
        self.calibrated = False
        self._samples: dict[int, QPosition] = {}
        self._coordinates_without_position: set[int] = set()
        self._address_corrections: dict[int, AddressCorrection] = {}
        self._seek_hints: dict[tuple[int, int], tuple[int, int]] = {}

    def reset(self) -> None:
        self._samples.clear()
        self._coordinates_without_position.clear()
        self._address_corrections.clear()

    def bounds(self, address: int) -> tuple[int, int]:
        if self.method == GapMethod.C:
            return playback_bounds(self.session.layout, address)
        first = self.session.layout.sessions[0]
        if (
            self.first_pregap
            and self.method == GapMethod.A
            and MIN_CD_LBA <= address < first.lead_out
        ):
            return MIN_CD_LBA, first.lead_out
        return session_bounds(self.session.layout, address)

    def sample_window(self, address: int) -> dict[int, QPosition]:
        reason = "No position observations for calibration"
        for _ in range(self.policy.attempts_per_sector):
            self.reset()
            self._seek_hints.clear()
            try:
                self._collect(address)
            except DeviceError as error:
                if error.code not in (
                    DeviceErrorCode.READ_FAILED,
                    DeviceErrorCode.TIMEOUT,
                ):
                    raise
                reason = str(error)
                continue
            if self._samples:
                return dict(self._samples)
        raise InconclusiveLayout(reason)

    def _check(self) -> None:
        self.cancel.check()
        if self.queries >= self.policy.max_queries or self.clock() >= self.deadline:
            raise WorkLimitReached()

    def _collect(self, center: int) -> dict[int, QPosition]:
        self._check()
        self._address_corrections.clear()
        lower, upper = self.bounds(center)
        self.queries += 1
        if self.method == GapMethod.A:
            start, end = max(lower, center - 12), min(upper, center + 13)
            batch = max(1, min(25, getattr(self.session, "subchannel_batch_size", 1)))
            chunks = []
            for address in range(start, end, batch):
                if chunks:
                    self._check()
                    self.queries += 1
                chunks.append(
                    self.session.read_subchannel(
                        SectorAddress(address),
                        SectorCount(min(batch, end - address)),
                        self.cancel,
                    )
                )
            raw = b"".join(chunks)
            if len(raw) != (end - start) * 96:
                raise DeviceError(
                    DeviceErrorCode.INVALID_RESPONSE, "Incomplete subchannel window"
                )
            positions, self._address_corrections = decode_window(
                raw,
                start,
                self.session.layout,
                self.correction if self.calibrated else None,
            )
            observations = list(positions.items())
            if self.calibrated:
                self._note_catalog_and_isrc_frames(raw, start)
        else:
            if not isinstance(self.session, PositionSession):
                raise DeviceError(
                    DeviceErrorCode.UNSUPPORTED,
                    f"Method {self.method.upper()} is unavailable",
                )
            requested = center
            start = (
                max(lower, requested - 25) if self.method == GapMethod.C else requested
            )
            end = (
                min(upper, requested + 25)
                if self.method == GapMethod.C
                else requested + 1
            )
            samples = self.session.read_position_samples(
                SectorAddress(start),
                SectorAddress(end),
                self.cancel,
                play=self.method == GapMethod.C,
            )
            observations = [(int(p.absolute), p) for p in samples]
        self.cancel.check()
        if self.clock() >= self.deadline:
            raise WorkLimitReached()
        for coordinate, position in observations:
            known = self._samples.get(coordinate)
            if known is not None and known != position:
                raise DeviceError(
                    DeviceErrorCode.INVALID_RESPONSE,
                    "Conflicting position observations",
                )
            self._samples[coordinate] = position
        return dict(observations)

    def _note_catalog_and_isrc_frames(self, raw: bytes, start: int) -> None:
        """Remember which coordinates of a window hold no position frame.

        Only a calibrated window says which sector a coordinate is, and so
        which frame count its catalog-number or ISRC frame must carry.
        """
        for offset in range(len(raw) // 96):
            coordinate = start + offset
            sector = raw[offset * 96 : (offset + 1) * 96]
            if holds_catalog_or_isrc_frame(sector, coordinate - self.correction):
                self._coordinates_without_position.add(coordinate)

    def _displace(self, center: int) -> None:
        """Read subchannel away from a window, so that a retry is a new read."""
        lower, upper = self.bounds(center)
        start = center - 4 * DISPLACEMENT_SECTORS
        if start < lower:
            start = center + 3 * DISPLACEMENT_SECTORS
        start = max(lower, min(start, upper - DISPLACEMENT_SECTORS))
        end = min(upper, start + DISPLACEMENT_SECTORS)

        batch = max(1, min(25, getattr(self.session, "subchannel_batch_size", 1)))
        for address in range(start, end, batch):
            self._check()
            self.queries += 1
            self.session.read_subchannel(
                SectorAddress(address),
                SectorCount(min(batch, end - address)),
                self.cancel,
            )

    def _confirm_address(self, address: int, requested: int) -> QPosition | None:
        candidate = self._address_corrections.get(address)
        if candidate is None:
            return None

        # Even Inaccurate mode requires a second acquisition for a correction.
        # Each window must supply its own unchanged surrounding positions.
        self._collect(requested)
        position = self._samples.get(address)
        if position is not None:
            if position != candidate.position:
                raise DeviceError(
                    DeviceErrorCode.INVALID_RESPONSE,
                    f"Conflicting position Q at sector {candidate.position.absolute}",
                )
            return position
        if self._address_corrections.get(address) != candidate:
            return None

        logger.debug(
            "Subchannel address corrected and CRC checked at sector %d; received %s",
            candidate.position.absolute,
            candidate.original.hex(),
        )
        self._samples[address] = candidate.position
        return candidate.position

    def coordinate(
        self,
        address: int,
        *,
        requested: int,
        fresh: bool = False,
        displace_first: bool = False,
    ) -> QPosition:
        if fresh:
            self.reset()
        lower, upper = self.bounds(requested)
        origin = requested
        if self.method == GapMethod.B:
            adjustment, confirmations = self._seek_hints.get((lower, upper), (0, 0))
            if confirmations >= 2:
                requested = max(lower, min(upper - 1, requested + adjustment))
        reason = "No position observation at the requested coordinate"
        for attempt in range(self.policy.attempts_per_sector):
            self._check()
            position = self._samples.get(address)
            if position is not None:
                return position
            if address in self._coordinates_without_position:
                raise NoPositionFrame(address - self.correction)

            try:
                if (attempt or displace_first) and self.method == GapMethod.A:
                    self._displace(requested)
                observations = self._collect(requested)
                corrected = self._confirm_address(address, requested)
            except DeviceError as error:
                if error.code not in (
                    DeviceErrorCode.READ_FAILED,
                    DeviceErrorCode.TIMEOUT,
                ):
                    raise
                reason = str(error)
                continue

            if corrected is not None:
                return corrected

            if address in observations:
                if self.method == GapMethod.B:
                    # Carry a placement hint only after two independent requests
                    # actually return their target. Cached hits cannot confirm it.
                    adjustment = requested - origin
                    previous, confirmations = self._seek_hints.get(
                        (lower, upper), (adjustment, 0)
                    )
                    confirmations = confirmations + 1 if previous == adjustment else 1
                    self._seek_hints[(lower, upper)] = (adjustment, confirmations)
                return observations[address]

            if self.method != GapMethod.A and observations:
                # A seek may settle beside its target. Use the complete window
                # only to steer a retry, never to calibrate reported coordinates.
                # Keep retries inside the original physical session/audio interval.
                nearest = min(observations, key=lambda value: abs(value - address))
                requested = max(lower, min(upper - 1, requested + address - nearest))
        if address in self._samples:
            return self._samples[address]
        if address in self._coordinates_without_position:
            raise NoPositionFrame(address - self.correction)
        raise InconclusiveLayout(reason)

    def read(self, address: int, *, fresh: bool) -> QPosition:
        return self._read(address, fresh=fresh, displace_first=False)

    def reread(self, address: int) -> QPosition:
        """Read a sector again from the disc, not from what the drive buffered.

        Method A reads elsewhere before every attempt, the first included.
        B and C seek or play anew for each acquisition, so theirs are new
        reads already.
        """
        return self._read(address, fresh=True, displace_first=True)

    def _read(self, address: int, *, fresh: bool, displace_first: bool) -> QPosition:
        coordinate = address + self.correction
        requested = coordinate if self.method == GapMethod.A else address
        position = self.coordinate(
            coordinate,
            requested=requested,
            fresh=fresh,
            displace_first=displace_first,
        )
        if self.method == GapMethod.A and position.absolute != address:
            raise InconclusiveLayout("Calibrated Q addresses a different sector")
        return replace(position, absolute=SectorAddress(address))
