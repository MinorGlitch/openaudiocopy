"""Session descriptors remain authoritative even for nonstandard disc shapes."""

from dataclasses import replace

import pytest
from support.subchannel import track

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError
from openaudiocopy.core.models.disc import DiscLayout, DiscSession
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.toc import decode_toc
from openaudiocopy.devices.virtual import GeneratedPcm, VirtualDrive


def full_toc(layout: DiscLayout) -> bytes:
    records = []
    for session in layout.sessions:
        members = [t for t in layout.tracks if layout.session_for(t) == session]
        points = [
            (0xA0, (session.first_track, 0, 0), False),
            (0xA1, (session.last_track, 0, 0), False),
        ]
        for number, lba, data in [
            (0xA2, session.lead_out, False),
            *((t.number, t.start, t.kind == "data") for t in members),
        ]:
            address = lba + 150
            points.append(
                (number, (address // 4500, address // 75 % 60, address % 75), data)
            )
        for point, msf, data in points:
            records.append(
                bytes(
                    (session.number, 0x14 if data else 0x10, 0, point, 0, 0, 0, 0, *msf)
                )
            )
    # Decoder must group descriptors, not depend on ordering by POINT or session.
    payload = b"".join(reversed(records))
    return (
        (len(payload) + 2).to_bytes(2, "big")
        + bytes((1, len(layout.sessions)))
        + payload
    )


def three_sessions() -> DiscLayout:
    return DiscLayout(
        "sessions",
        (
            track(1, 0, 100),
            track(2, 100, 200),
            track(3, 11600, 11700, data=True),
            track(4, 18600, 18700),
        ),
        SectorAddress(18700),
        (
            DiscSession(1, 1, 2, SectorAddress(200)),
            DiscSession(2, 3, 3, SectorAddress(11700)),
            DiscSession(3, 4, 4, SectorAddress(18700)),
        ),
    )


def test_full_toc_keeps_each_session_leadout_and_discovery_status() -> None:
    truth = three_sessions()
    result = decode_toc(full_toc(truth), truth.media_id)
    assert result.sessions == truth.sessions
    assert [(t.number, t.start, t.end, t.kind) for t in result.tracks] == [
        (t.number, t.start, t.end, t.kind) for t in truth.tracks
    ]
    assert all(not t.pregap_known and not t.indices_complete for t in result.tracks)
    assert result.audio_regions() == ((0, 200), (18600, 18700))
    assert result.toc_hash == truth.toc_hash


def test_nonstandard_session_spacing_preserves_observed_a2() -> None:
    layout = three_sessions()
    layout = replace(
        layout,
        tracks=(replace(layout.tracks[0], end=SectorAddress(99)), *layout.tracks[1:]),
    )
    # A shortened readable track is distinct from its next TOC INDEX 01.
    assert layout.audio_regions() == ((0, 99), (100, 200), (18600, 18700))
    changed = replace(
        layout,
        sessions=(
            replace(layout.sessions[0], lead_out=SectorAddress(201)),
            *layout.sessions[1:],
        ),
    )
    assert changed.toc_hash != layout.toc_hash
    observed = decode_toc(full_toc(changed), "changed")
    assert observed.tracks[1].end == 201


@pytest.mark.parametrize("fault", ["overlap", "duplicate", "missing", "wrong-session"])
def test_bad_multisession_descriptors_are_not_flattened_or_guessed(fault: str) -> None:
    data = bytearray(full_toc(three_sessions()))
    if fault == "overlap":
        # Last track in session three now claims the earlier session's address.
        data[12:15] = bytes((0, 2, 0))
    elif fault == "duplicate":
        data += data[4:15]
        data[:2] = (len(data) - 2).to_bytes(2, "big")
    elif fault == "missing":
        data[7] = 0xB0
    else:
        data[4] = 4
    with pytest.raises(DeviceError):
        decode_toc(bytes(data), "bad")


@pytest.mark.parametrize("start,count", [(199, 2), (200, 1), (11600, 1), (18599, 2)])
def test_virtual_audio_has_the_same_session_and_data_boundaries(
    start: int, count: int
) -> None:
    layout = three_sessions()
    drive = VirtualDrive(layout, GeneratedPcm())
    with drive.open(layout.media_id) as session:
        with pytest.raises(DeviceError):
            session.read(SectorAddress(start), SectorCount(count), CancellationToken())
        assert (
            len(
                session.read(
                    SectorAddress(18600), SectorCount(1), CancellationToken()
                ).pcm
            )
            == 2352
        )
