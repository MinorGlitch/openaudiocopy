"""Recover complete text strings from validated CD-Text language blocks."""

from .cdtext_packs import Block, Pack
from .identifiers import valid_catalog, valid_isrc

_FIELDS = {
    0x80: "TITLE",
    0x81: "ARTIST",
    0x82: "LYRICIST",
    0x83: "COMPOSER",
    0x84: "ARRANGER",
    0x85: "COMMENT",
    0x86: "DISC_ID",
}
_GENRES = (
    "",
    "",
    "Adult Contemporary",
    "Alternative Rock",
    "Children's Music",
    "Classical",
    "Contemporary Christian",
    "Country",
    "Dance",
    "Easy Listening",
    "Erotic",
    "Folk",
    "Gospel",
    "Hip Hop",
    "Jazz",
    "Latin",
    "Musical",
    "New Age",
    "Opera",
    "Operetta",
    "Pop Music",
    "Rap",
    "Reggae",
    "Rock Music",
    "Rhythm & Blues",
    "Sound Effects",
    "Spoken Word",
    "World Music",
)


def decode_fields(
    block: Block,
) -> tuple[list[tuple[int, str, str]], list[str]]:
    fields: list[tuple[int, str, str]] = []
    warnings: list[str] = []
    for kind in range(0x80, 0x8F):
        packs = tuple(pack for pack in block.packs if pack.kind == kind)
        if not packs:
            continue
        if kind in (0x88, 0x89):
            continue  # Keep the track count from the separately read TOC.
        if 0x8A <= kind <= 0x8D:
            warnings.append(f"unsupported private field 0x{kind:02X} was omitted")
            continue
        if kind == 0x87:
            genre = _genre(packs)
            if genre:
                fields.append((0, "GENRE", genre))
            continue

        codec = block.codec if kind <= 0x85 else "ascii"
        values = _strings(packs, block, codec)
        for track, value in sorted(values.items()):
            if not value:
                continue
            if kind == 0x86 and _has_controls(value):
                warnings.append("a non-displayable disc identification was omitted")
                continue
            if kind == 0x8E:
                if track == 0:
                    if not valid_catalog(value):
                        warnings.append("an invalid catalog number was omitted")
                        continue
                    name = "BARCODE"
                else:
                    if not valid_isrc(value):
                        warnings.append(
                            f"an invalid ISRC for track {track} was omitted"
                        )
                        continue
                    name = "ISRC"
                    value = value.upper()
            else:
                name = _FIELDS[kind]
            fields.append((track, name, value))

    return fields, warnings


def _strings(packs: tuple[Pack, ...], block: Block, codec: str) -> dict[int, str]:
    width = 2 if packs[0].double_byte else 1
    if width == 2 and codec != "cp932":
        raise ValueError("double-byte text uses an incompatible character encoding")

    values: dict[int, str] = {}
    pending = bytearray()
    current = 0
    for pack in packs:
        if pack.double_byte != (width == 2):
            raise ValueError("character width changes inside a text field")
        if pending == b"\0" and pack.position == 0 and pack.track != current:
            # A final padding byte may occupy an odd position after mixed-width
            # MS-JIS. A new field header distinguishes it from continued text.
            pending.clear()
        if pending:
            if pack.track != current or pack.position != min(len(pending) // width, 15):
                raise ValueError("text continuation has an inconsistent position")
        else:
            if pack.position:
                raise ValueError("text continuation has no preceding text")
            current = pack.track
        if current != 0 and not block.first_track <= current <= block.last_track:
            raise ValueError("text names a track outside its block")
        if pack.kind == 0x86 and current != 0:
            raise ValueError("disc identification is attached to a track")

        for byte in pack.payload:
            if byte:
                if current > block.last_track or (pack.kind == 0x86 and current != 0):
                    raise ValueError("text extends beyond the block's track range")
                if width == 2 and pending.endswith(b"\0"):
                    raise ValueError("double-byte text has an incomplete terminator")
                pending.append(byte)
                continue

            if width == 2:
                if not pending.endswith(b"\0"):
                    pending.append(0)
                    continue
                pending.pop()

            if pending:
                # Disc identification is ASCII text/binary. Control bytes are
                # legal there, but cannot be offered as native display text.
                value = _decode(
                    bytes(pending),
                    codec,
                    width,
                    allow_controls=pack.kind == 0x86,
                )
                if value == "\t" and pack.kind != 0x86:
                    if current <= block.first_track:
                        raise ValueError("repeat marker has no preceding track")
                    value = values.get(current - 1, "")
                    if not value:
                        raise ValueError("repeat marker follows an empty track")
                if current in values:
                    raise ValueError("a text field defines the same track twice")
                values[current] = value
                pending.clear()
            elif current in values:
                raise ValueError("a text field redefines a previous track")

            current = block.first_track if current == 0 else current + 1

    if pending and pending != b"\0":
        raise ValueError("text field has no terminating null character")
    return values


def _decode(
    raw: bytes,
    codec: str,
    width: int,
    *,
    allow_controls: bool = False,
) -> str:
    if raw == b"\t" * width:
        return "\t"
    try:
        text = raw.decode(codec, errors="strict")
    except UnicodeDecodeError as error:
        raise ValueError("text is invalid for its character encoding") from error
    if not allow_controls and _has_controls(text):
        raise ValueError("text contains a control character")
    return text


def _has_controls(text: str) -> bool:
    return any(ord(character) < 32 or ord(character) == 127 for character in text)


def _genre(packs: tuple[Pack, ...]) -> str:
    code = packs[0].payload[:2]
    pending = bytearray()
    ended = False
    for index, pack in enumerate(packs):
        if pack.track or pack.double_byte or pack.position != min(len(pending), 15):
            raise ValueError("genre text has an inconsistent position")
        payload = pack.payload
        # Both conventions exist: only the first pack has the binary prefix,
        # or every continuation repeats it. ASCII text cannot start with it.
        if index == 0 or payload[:2] == code:
            payload = payload[2:]
        for value in payload:
            if value == 0:
                ended = True
            elif ended:
                raise ValueError("genre has data after its terminator")
            else:
                pending.append(value)
    if not ended:
        raise ValueError("genre text has no terminating null character")
    if pending:
        return _decode(bytes(pending), "ascii", 1)
    number = int.from_bytes(code, "big")
    return _GENRES[number] if number < len(_GENRES) else ""
