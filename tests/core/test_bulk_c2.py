"""Exhaust C2 pointer values and PCM byte orders through the hardware decoder."""

import pytest

from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.devices.hardware.audio import decode_audio
from openaudiocopy.devices.hardware.interfaces import AudioTransfer, ByteOrder


@pytest.mark.parametrize("byte_order", list(ByteOrder))
def test_c2_nibbles_cover_all_pointer_values(byte_order: ByteOrder) -> None:
    pcm = bytes(range(256)) * 9 + bytes(range(48))
    pointers = bytes(range(256)) + bytes(38)
    clean = pcm + bytes(294)
    transfer = AudioTransfer(
        data=clean + pcm + pointers + clean,
        c2_pointers=True,
        byte_order=byte_order,
    )
    actual, flags = decode_audio(transfer, SectorCount(3), c2=True)
    expected = bytearray(pcm * 3)
    if byte_order == ByteOrder.BIG:
        expected[::2], expected[1::2] = expected[1::2], expected[::2]
    assert actual == expected
    masks = bytearray()
    for pointer in pointers:
        for nibble in (pointer >> 4, pointer & 15):
            if byte_order == ByteOrder.BIG:
                nibble = ((nibble & 10) >> 1) | ((nibble & 5) << 1)
            masks.append(nibble)
    assert flags == bytes(588) + masks + bytes(588)


def test_little_endian_pcm_reuses_the_immutable_transfer() -> None:
    pcm = bytes(2352)
    actual, flags = decode_audio(AudioTransfer(pcm), SectorCount(1), c2=False)
    assert actual is pcm
    assert flags is None
