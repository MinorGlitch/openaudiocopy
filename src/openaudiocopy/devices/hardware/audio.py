"""Normalize sector payloads before they enter the sample/recovery pipeline."""

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SECTOR_BYTES, SectorCount

from .contracts import AudioTransfer, ByteOrder

_HIGH_FLAGS = bytes(bool(pointer & 0xF0) for pointer in range(256))
_LOW_FLAGS = bytes(bool(pointer & 0x0F) for pointer in range(256))


def decode_audio(
    transfer: AudioTransfer, count: SectorCount, *, c2: bool
) -> tuple[bytes, bytes | None]:
    if transfer.c2_pointers != c2:
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Unexpected C2 response format"
        )

    stride = SECTOR_BYTES + (294 if c2 else 0)
    if count <= 0 or len(transfer.data) != count * stride:
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Incomplete or oversized audio response"
        )

    if not isinstance(transfer.byte_order, ByteOrder):
        raise DeviceError(DeviceErrorCode.INVALID_RESPONSE, "Unknown PCM byte order")

    if not c2 and transfer.byte_order == ByteOrder.LITTLE:
        return transfer.data, None

    pcm = bytearray(count * SECTOR_BYTES)
    flags = bytearray(count * 588) if c2 else bytearray()
    for offset in range(0, len(transfer.data), stride):
        sector = offset // stride
        pcm[sector * SECTOR_BYTES : (sector + 1) * SECTOR_BYTES] = transfer.data[
            offset : offset + SECTOR_BYTES
        ]
        if c2:
            pointers = transfer.data[offset + SECTOR_BYTES : offset + stride]
            # Clean sectors retain the preallocated zero flags. The two nibbles
            # cover consecutive stereo frames, regardless of PCM byte order.
            if pointers.count(0) != len(pointers):
                first, end = sector * 588, (sector + 1) * 588
                flags[first:end:2] = pointers.translate(_HIGH_FLAGS)
                flags[first + 1 : end : 2] = pointers.translate(_LOW_FLAGS)

    if transfer.byte_order == ByteOrder.BIG:
        pcm[::2], pcm[1::2] = pcm[1::2], pcm[::2]

    return bytes(pcm), bytes(flags) if c2 else None
