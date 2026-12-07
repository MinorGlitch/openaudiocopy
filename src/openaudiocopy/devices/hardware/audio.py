"""Normalize sector payloads before they enter the sample/recovery pipeline."""

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SECTOR_BYTES, SectorCount

from .interfaces import AudioTransfer, ByteOrder

_HIGH_MASKS = bytes(pointer >> 4 for pointer in range(256))
_LOW_MASKS = bytes(pointer & 0x0F for pointer in range(256))
_SWAPPED_MASKS = bytes(((mask & 0xA) >> 1) | ((mask & 0x5) << 1) for mask in range(256))
# A frame's mask holds one bit per byte, the left channel's two bytes high.
_CHANNEL_MASKS = bytes(((mask & 0xC) >> 2) | ((mask & 0x3) << 2) for mask in range(256))


def validate_audio_size(data: bytes, expected_bytes: int) -> None:
    """A short audio read can be retried; an excess response is a protocol error."""
    if len(data) < expected_bytes:
        raise DeviceError(DeviceErrorCode.READ_FAILED, "Incomplete audio transfer")
    if len(data) > expected_bytes:
        raise DeviceError(DeviceErrorCode.INVALID_RESPONSE, "Oversized audio response")


def decode_audio(
    transfer: AudioTransfer, count: SectorCount, *, c2: bool
) -> tuple[bytes, bytes | None]:
    if transfer.c2_pointers != c2:
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Unexpected C2 response format"
        )

    stride = SECTOR_BYTES + (294 if c2 else 0)
    if count <= 0:
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Invalid audio sector count"
        )

    if not isinstance(transfer.byte_order, ByteOrder):
        raise DeviceError(DeviceErrorCode.INVALID_RESPONSE, "Unknown PCM byte order")

    validate_audio_size(transfer.data, count * stride)

    if not c2 and transfer.byte_order == ByteOrder.LITTLE:
        return transfer.data, None

    pcm = bytearray(count * SECTOR_BYTES)
    masks = bytearray(count * 588) if c2 else bytearray()
    for offset in range(0, len(transfer.data), stride):
        sector = offset // stride
        pcm[sector * SECTOR_BYTES : (sector + 1) * SECTOR_BYTES] = transfer.data[
            offset : offset + SECTOR_BYTES
        ]
        if c2:
            pointers = transfer.data[offset + SECTOR_BYTES : offset + stride]
            # Keep all four byte warnings. Collapsing a nibble would discard a
            # clean channel word needed to locate fragments around damaged audio.
            if pointers.count(0) != len(pointers):
                first, end = sector * 588, (sector + 1) * 588
                masks[first:end:2] = pointers.translate(_HIGH_MASKS)
                masks[first + 1 : end : 2] = pointers.translate(_LOW_MASKS)

    if transfer.byte_order == ByteOrder.BIG:
        pcm[::2], pcm[1::2] = pcm[1::2], pcm[::2]
        masks = masks.translate(_SWAPPED_MASKS)

    return bytes(pcm), bytes(masks) if c2 else None


def swap_channels(pcm: bytes, masks: bytes | None) -> tuple[bytes, bytes | None]:
    """Exchange the left and right samples of every stereo frame."""
    swapped = bytearray(len(pcm))
    swapped[0::4], swapped[1::4] = pcm[2::4], pcm[3::4]
    swapped[2::4], swapped[3::4] = pcm[0::4], pcm[1::4]
    if masks is None:
        return bytes(swapped), None
    return bytes(swapped), masks.translate(_CHANNEL_MASKS)
