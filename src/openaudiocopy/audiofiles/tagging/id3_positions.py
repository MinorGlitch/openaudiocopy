"""Keep chapter and seek-index positions attached to unchanged MPEG audio."""

UNKNOWN_OFFSET = 0xFFFFFFFF


def _string_end(data: bytes, start: int) -> int:
    end = data.find(b"\0", start)
    if end < 0:
        raise ValueError("Truncated ID3 chapter identifier")
    return end + 1


def relocate_audio_positions(
    raw: bytes,
    version: int,
    old_audio_start: int,
    new_audio_start: int,
    *,
    depth: int = 0,
) -> bytes:
    identifier = raw[:4]
    delta = new_audio_start - old_audio_start
    if not delta or identifier not in (b"CHAP", b"CTOC", b"ASPI"):
        return raw
    if depth > 8:
        raise ValueError("ID3 chapters are nested too deeply")
    if raw[9]:
        raise ValueError(
            "Cannot move audio with compressed, encrypted or otherwise "
            "encoded ID3 position frames"
        )

    if identifier == b"ASPI":
        return _relocate_seek_index(raw, old_audio_start, delta)

    position = _string_end(raw, 10)
    updated = bytearray(raw)
    if identifier == b"CHAP":
        if position + 16 > len(raw):
            raise ValueError("Truncated ID3 chapter positions")
        # Times stay unchanged. Byte offsets are relative to the whole file,
        # while 0xFFFFFFFF means the chapter uses its time position instead.
        for first in (position + 8, position + 12):
            offset = int.from_bytes(raw[first : first + 4], "big")
            if offset == UNKNOWN_OFFSET:
                continue
            if offset < old_audio_start or not 0 <= offset + delta < UNKNOWN_OFFSET:
                raise ValueError("ID3 chapter byte position cannot follow the audio")
            updated[first : first + 4] = (offset + delta).to_bytes(4, "big")
        position += 16
    else:
        if position + 2 > len(raw):
            raise ValueError("Truncated ID3 chapter table")
        children = raw[position + 1]
        position += 2
        for _ in range(children):
            position = _string_end(raw, position)

    # Optional subframes may include further chapters or tables. Replace only
    # their fixed-width offsets, leaving text, flags and padding bytes intact.
    while position < len(raw) and raw[position] != 0:
        if position + 10 > len(raw):
            raise ValueError("Truncated ID3 chapter subframe")
        size_bytes = raw[position + 4 : position + 8]
        if version == 4:
            if any(value & 128 for value in size_bytes):
                raise ValueError("Invalid ID3 chapter subframe size")
            size = sum(
                value << shift
                for value, shift in zip(size_bytes, (21, 14, 7, 0), strict=True)
            )
        else:
            size = int.from_bytes(size_bytes, "big")
        end = position + 10 + size
        if end > len(raw):
            raise ValueError("Truncated ID3 chapter subframe")
        updated[position:end] = relocate_audio_positions(
            raw[position:end],
            version,
            old_audio_start,
            new_audio_start,
            depth=depth + 1,
        )
        position = end
    if any(raw[position:]):
        raise ValueError("Invalid ID3 chapter padding")
    return bytes(updated)


def _relocate_seek_index(raw: bytes, old_audio_start: int, delta: int) -> bytes:
    if len(raw) < 21:
        raise ValueError("Truncated ID3 seek index")
    points = int.from_bytes(raw[18:20], "big")
    bits = raw[20]
    if bits not in (8, 16) or len(raw) != 21 + points * (bits // 8):
        raise ValueError("Invalid ID3 seek index points")

    # ID3v2.4 section 4.30: S is absolute; L and Fi describe the unchanged
    # indexed audio. Only S moves when the metadata prefix changes size.
    offset = int.from_bytes(raw[10:14], "big")
    moved = offset + delta
    if offset < old_audio_start or not 0 <= moved <= 0xFFFFFFFF:
        raise ValueError("ID3 seek index byte position cannot follow the audio")
    return raw[:10] + moved.to_bytes(4, "big") + raw[14:]
