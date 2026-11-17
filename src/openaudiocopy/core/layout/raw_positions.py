"""Validate addressed Q windows and isolate narrowly recoverable address damage."""

from dataclasses import dataclass

from openaudiocopy.core.models.disc import DiscLayout

from .subchannel import QPosition, decode_q_position, extract_q


@dataclass(frozen=True, slots=True)
class AddressCorrection:
    position: QPosition
    original: bytes


def _timing_matches(position: QPosition, layout: DiscLayout) -> bool:
    track = next((t for t in layout.tracks if t.number == position.track), None)
    if track is None or position.kind != track.kind:
        return False
    if position.index == 0:
        return (
            position.absolute < track.start
            and track.start - position.absolute - position.relative in (0, 1)
        )
    return (
        track.start <= position.absolute < track.end
        and track.start + position.relative == position.absolute
    )


def _restore_address(
    packet: bytes, expected: int, layout: DiscLayout
) -> QPosition | None:
    """Restore only a known absolute address, retaining the received CRC.

    The calibrated request and unchanged program-relative time must agree.
    INDEX 00 countdowns cannot establish an address here. No track, index,
    relative time, flags or checksum byte may be changed to make a packet fit.
    """
    time = expected + 150
    if not 0 <= time < 100 * 60 * 75:
        return None
    parts = (time // 4500, time // 75 % 60, time % 75)
    absolute = bytes(part // 10 * 16 + part % 10 for part in parts)
    changed_bits = sum(
        (old ^ new).bit_count() for old, new in zip(packet[7:10], absolute, strict=True)
    )
    if changed_bits != 1:
        return None
    corrected = packet[:7] + absolute + packet[10:]
    try:
        position = decode_q_position(corrected)
    except ValueError:
        return None
    if position is None or position.index == 0 or not _timing_matches(position, layout):
        return None
    return position


def decode_window(
    raw: bytes,
    start: int,
    layout: DiscLayout,
    correction: int | None,
) -> tuple[dict[int, QPosition], dict[int, AddressCorrection]]:
    """Separate unchanged observations from corrections needing another read.

    None means uncalibrated. Such windows may establish calibration but never
    correct addresses. A CRC-valid packet for another sector is stale, not a
    correction candidate. Neighbours must be unchanged, CRC-valid observations
    from this acquisition; corrected packets cannot support other corrections.
    """
    positions: dict[int, QPosition] = {}
    damaged: dict[int, bytes] = {}
    for offset in range(len(raw) // 96):
        coordinate = start + offset
        packet = extract_q(raw[offset * 96 : (offset + 1) * 96])
        try:
            position = decode_q_position(packet)
        except ValueError:
            damaged[coordinate] = packet
            continue
        if position is not None and (
            correction is None or position.absolute == coordinate - correction
        ):
            positions[coordinate] = position

    corrected: dict[int, AddressCorrection] = {}
    if correction is None:
        return positions, corrected
    for coordinate, packet in damaged.items():
        before = positions.get(coordinate - 1)
        after = positions.get(coordinate + 1)
        if (
            before is None
            or after is None
            or not _timing_matches(before, layout)
            or not _timing_matches(after, layout)
        ):
            continue
        position = _restore_address(packet, coordinate - correction, layout)
        if position is not None and before.ordinal <= position.ordinal <= after.ordinal:
            corrected[coordinate] = AddressCorrection(position, packet)
    return positions, corrected
