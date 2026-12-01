"""Wire-format validation and exact PCM normalization at the hardware boundary."""

from dataclasses import replace

import pytest
from support.scripted_drive import full_toc

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.devices.hardware.audio import decode_audio
from openaudiocopy.devices.hardware.interfaces import AudioTransfer, ByteOrder
from openaudiocopy.devices.hardware.toc import decode_toc


def test_full_toc_retains_track_types_and_binary_msf() -> None:
    layout = decode_toc(full_toc(((3, 0, False), (4, 4, True))), "media")
    assert [(t.number, t.start, t.end, t.kind) for t in layout.tracks] == [
        (3, 0, 4, TrackKind.AUDIO),
        (4, 4, 8, TrackKind.DATA),
    ]
    assert layout.lead_out == 8
    assert all(not track.indices for track in layout.tracks)


@pytest.mark.parametrize("control", [0, 1, 2, 3])
def test_audio_control_flags_survive_toc_decoding(control: int) -> None:
    data = bytearray(full_toc())
    for offset in range(4, len(data), 11):
        if data[offset + 3] == 1:
            data[offset + 1] = 0x10 | control
    track = decode_toc(bytes(data), "media").tracks[0]
    assert track.kind == TrackKind.AUDIO
    assert track.pre_emphasis is bool(control & 1)
    assert track.copy_permitted is bool(control & 2)


@pytest.mark.parametrize(
    "mutation", ["short", "extra", "length", "duplicate", "missing", "msf", "order"]
)
def test_invalid_toc_is_never_partial_geometry(mutation: str) -> None:
    data = bytearray(full_toc())
    if mutation == "short":
        data.pop()
    elif mutation == "extra":
        data += b"\0"
    elif mutation == "length":
        data[1] ^= 1
    elif mutation == "duplicate":
        data[-8] = 1
    elif mutation == "missing":
        data[7] = 0xB0
    elif mutation == "msf":
        data[-2] = 60
    else:
        data[-3:] = b"\0\2\0"

    with pytest.raises(DeviceError) as caught:
        decode_toc(bytes(data), "media")
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


def test_missing_session_descriptors_are_rejected() -> None:
    data = bytearray(full_toc())
    data[3] = 2
    with pytest.raises(DeviceError) as caught:
        decode_toc(bytes(data), "media")
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize("order", list(ByteOrder))
def test_pcm_and_c2_pointers_preserve_frame_positions(order: ByteOrder) -> None:
    pcm = b"\x01\x80\xfe\x7f" * 1176
    wire = pcm if order == ByteOrder.LITTLE else b"\x80\x01\x7f\xfe" * 1176
    first, second = bytearray(294), bytearray(294)
    first[0], first[-1] = 0x80, 0x01
    second[10] = 0x10
    transfer = AudioTransfer(wire[:2352] + first + wire[2352:] + second, order, True)
    decoded, flags = decode_audio(transfer, SectorCount(2), c2=True)
    assert decoded == pcm
    assert flags is not None
    assert [index for index, flagged in enumerate(flags) if flagged] == [0, 587, 608]


@pytest.mark.parametrize("order", list(ByteOrder))
def test_every_c2_bit_preserves_its_normalized_pcm_byte(order: ByteOrder) -> None:
    for bit in range(2352):
        pointers = bytearray(294)
        pointers[bit // 8] = 1 << (7 - bit % 8)
        _, flags = decode_audio(
            AudioTransfer(bytes(2352) + pointers, order, c2_pointers=True),
            SectorCount(1),
            c2=True,
        )
        assert flags is not None
        assert len(flags) - flags.count(0) == 1
        normalized_byte = bit if order == ByteOrder.LITTLE else bit ^ 1
        assert flags[bit // 4] == 1 << (3 - normalized_byte % 4), bit


@pytest.mark.parametrize("size", [0, 2351, 2353, 2646])
def test_short_or_misdescribed_audio_is_rejected(size: int) -> None:
    with pytest.raises(DeviceError):
        decode_audio(AudioTransfer(bytes(size)), SectorCount(1), c2=False)

    with pytest.raises(DeviceError):
        decode_audio(
            replace(AudioTransfer(bytes(2352)), c2_pointers=True),
            SectorCount(1),
            c2=False,
        )
