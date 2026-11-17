"""Byte-level C2 warnings in normalized little-endian stereo PCM."""

_LEFT_WORD = bytes(bool(mask & 0xC) for mask in range(256))
_RIGHT_WORD = bytes(bool(mask & 0x3) for mask in range(256))


def word_flags(masks: bytes) -> bytes:
    """Expand frame nibbles into flags for the two original 16-bit words."""
    flags = bytearray(len(masks) * 2)
    flags[::2] = masks.translate(_LEFT_WORD)
    flags[1::2] = masks.translate(_RIGHT_WORD)
    return bytes(flags)


def valid_masks(masks: bytes, frames: int) -> bool:
    return (
        isinstance(masks, bytes) and len(masks) == frames and max(masks, default=0) < 16
    )
