"""Encode the same MMC TOC and raw subchannel data returned by physical adapters."""

from openaudiocopy.core.models.disc import DiscLayout, TrackKind


def _msf(sector: int) -> bytes:
    return bytes((sector // 4500, sector // 75 % 60, sector % 75))


def full_toc(layout: DiscLayout) -> bytes:
    entries = []
    for session in layout.sessions:
        members = [
            t
            for t in layout.tracks
            if session.first_track <= t.number <= session.last_track
        ]
        for point, position in (
            (0xA0, bytes((session.first_track, 0, 0))),
            (0xA1, bytes((session.last_track, 0, 0))),
            (0xA2, _msf(session.lead_out + 150)),
        ):
            entries.append(
                bytes((session.number, 0x10, 0, point, 0, 0, 0, 0)) + position
            )
        for track in members:
            control = (
                4 if track.kind == TrackKind.DATA else 2 | int(bool(track.emphasis.toc))
            )
            entries.append(
                bytes((session.number, 0x10 | control, 0, track.number, 0, 0, 0, 0))
                + _msf(track.start + 150)
            )
    body = bytes((layout.sessions[0].number, layout.sessions[-1].number))
    body += b"".join(entries)
    return len(body).to_bytes(2, "big") + body


def _bcd(value: int) -> int:
    return value // 10 * 16 + value % 10


def subchannel(layout: DiscLayout, sector: int) -> bytes:
    track = next(
        (t for t in reversed(layout.tracks) if t.pregap_start <= sector < t.end), None
    )
    if track is None:
        raise ValueError("No subchannel in the inter-session space")
    index = max((i.number for i in track.indices if i.position <= sector), default=0)
    relative = abs(sector - track.start)
    control = 4 if track.kind == TrackKind.DATA else 2 | int(bool(track.emphasis.toc))
    q = bytearray(((control << 4) | 1, _bcd(track.number), _bcd(index)))
    q.extend(_bcd(v) for v in _msf(relative))
    q.append(0)
    q.extend(_bcd(v) for v in _msf(sector + 150))
    return _raw(q)


def catalog_subchannel(sector: int) -> bytes:
    """Encode a catalog-number frame, which carries no track, index or address.

    Its last byte continues the frame count of the absolute time, as on a
    pressed disc.
    """
    q = bytearray((0x22,))
    q.extend(bytes.fromhex("01234567890120"))
    q.append(0)
    q.append(_bcd((sector + 150) % 75))
    return _raw(q)


def _raw(q: bytearray) -> bytes:
    """Append the Q checksum and spread the frame over raw P-W symbols."""
    crc = 0
    for value in q:
        crc ^= value << 8
        for _ in range(8):
            crc = ((crc << 1) ^ (0x1021 if crc & 0x8000 else 0)) & 0xFFFF
    q.extend((crc ^ 0xFFFF).to_bytes(2, "big"))
    return bytes(((value >> bit) & 1) << 6 for value in q for bit in range(7, -1, -1))


def frames_without_position(layout: DiscLayout) -> frozenset[int]:
    """Sectors that hold catalog frames in the gap-boundary condition.

    One lies on the second track's pregap boundary, which places that index
    within one sector. One is the last sector before the third track, which
    follows on without a gap and must not get a one-sector pregap. Two lie
    across the fourth track's boundary, which leaves its gap undetermined.
    """
    second, third, fourth = layout.tracks[1:4]
    return frozenset(
        (
            second.pregap_start,
            third.start - 1,
            fourth.pregap_start - 1,
            fourth.pregap_start,
        )
    )
