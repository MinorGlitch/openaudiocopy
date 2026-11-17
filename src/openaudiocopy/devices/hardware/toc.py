"""Strict MMC full-TOC decoding, shared by native hardware adapters."""

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import DiscLayout, DiscSession, DiscTrack, TrackKind
from openaudiocopy.core.models.emphasis import DiscEmphasis
from openaudiocopy.core.models.units import SectorAddress

MAX_TOC_BYTES = 4096


def _lba(msf: bytes) -> SectorAddress:
    minute, second, frame = msf
    if minute > 99 or second >= 60 or frame >= 75:
        raise ValueError("Invalid binary MSF address")

    address = (minute * 60 + second) * 75 + frame - 150
    if address < 0:
        raise ValueError("TOC address precedes the supported audio area")

    return SectorAddress(address)


def decode_toc(data: bytes, media_id: str) -> DiscLayout:
    try:
        return _decode(data, media_id)
    except (ValueError, IndexError) as error:
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, f"Invalid disc TOC: {error}"
        ) from error


def _decode(data: bytes, media_id: str) -> DiscLayout:
    if not 4 <= len(data) <= MAX_TOC_BYTES or int.from_bytes(
        data[:2], "big"
    ) + 2 != len(data):
        raise ValueError("TOC length does not match the transferred bytes")

    if (len(data) - 4) % 11:
        raise ValueError("Truncated full-TOC descriptor")

    first_session, last_session = data[2:4]
    if not 1 <= first_session <= last_session <= 99:
        raise ValueError("Invalid session numbers")

    if first_session != 1:
        raise ValueError("A complete TOC must begin with session one")

    groups: dict[int, dict[int, bytes]] = {
        number: {} for number in range(1, last_session + 1)
    }
    for offset in range(4, len(data), 11):
        record = data[offset : offset + 11]
        if record[0] not in groups:
            raise ValueError("Descriptor belongs to another session")

        point = record[3]
        if record[1] >> 4 != 1 or not (1 <= point <= 99 or point in (0xA0, 0xA1, 0xA2)):
            continue

        records = groups[record[0]]
        if point in records:
            raise ValueError("Duplicate TOC track or session marker")

        records[point] = record

    tracks = []
    sessions = []
    for number, records in groups.items():
        members, session = _session(number, records)
        tracks.extend(members)
        sessions.append(session)
    return DiscLayout(media_id, tuple(tracks), sessions[-1].lead_out, tuple(sessions))


def _session(
    number: int, records: dict[int, bytes]
) -> tuple[tuple[DiscTrack, ...], DiscSession]:
    if not all(marker in records for marker in (0xA0, 0xA1, 0xA2)):
        raise ValueError("Missing session start, end or lead-out")

    first, last = records[0xA0][8], records[0xA1][8]
    if not 1 <= first <= last <= 99:
        raise ValueError("Invalid first/last track")

    if {point for point in records if point < 100} != set(range(first, last + 1)):
        raise ValueError("Missing or unexpected TOC tracks")

    lead_out = _lba(records[0xA2][8:11])
    starts = [_lba(records[number][8:11]) for number in range(first, last + 1)]
    if any(
        records[number][1] & 8 and not records[number][1] & 4
        for number in range(first, last + 1)
    ):
        raise DeviceError(
            DeviceErrorCode.UNSUPPORTED, "Four-channel CD audio is not supported"
        )

    ends = [*starts[1:], lead_out]
    tracks = tuple(
        DiscTrack(
            number,
            start,
            end,
            TrackKind.DATA if records[number][1] & 4 else TrackKind.AUDIO,
            pregap_known=False,
            indices_complete=False,
            emphasis=DiscEmphasis(toc=bool(records[number][1] & 1)),
            copy_permitted=bool(records[number][1] & 2),
        )
        for number, start, end in zip(range(first, last + 1), starts, ends, strict=True)
    )
    return tracks, DiscSession(number, first, last, lead_out)
