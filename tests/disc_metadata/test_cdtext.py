"""Authored wire examples with an independent bitwise pack CRC."""

import binascii
from collections import Counter

import pytest
from support.cdtext import Spec, _pack, cdtext_block, cdtext_crc, cdtext_response

from openaudiocopy.core.disc_metadata import parse_cd_text


def _values(
    response: bytes, tracks: tuple[int, ...] = (1, 2)
) -> dict[tuple[int, str], str]:
    result = parse_cd_text(response, tracks)
    assert result.issues == ()
    assert len(result.blocks) == 1
    return {(field.track, field.name): field.value for field in result.blocks[0].fields}


def test_independent_crc_matches_published_sony_size_pack() -> None:
    # Sony sample reproduced in libburn/doc/cdtext.txt. Its CRC was not computed
    # by OAC or by this test's fixture builder.
    pack = bytes.fromhex("8f 02 2c 00 00 00 00 00 09 00 00 00 00 00 00 00 11 45")
    assert cdtext_crc(pack[:16]) == pack[16:]


def test_empty_response_and_unused_transfer_buffer() -> None:
    assert parse_cd_text(bytes.fromhex("00020000"), (1,)).blocks == ()
    assert parse_cd_text(bytes.fromhex("00020000") + bytes(128), (1,)).issues == ()


def test_frozen_complete_response() -> None:
    # Frozen separately from the production decoder and runtime demo generator.
    response = bytes.fromhex(
        "005c0000"
        "80000000416c62756d004f6e65005477f670"
        "800201026f0000000000000000000000ebf3"
        "8f000200000102000200000000000000f133"
        "8f01030000000000000000030400000089e8"
        "8f02040000000000090000000000000067e1"
    )
    assert _values(response) == {
        (0, "TITLE"): "Album",
        (1, "TITLE"): "One",
        (2, "TITLE"): "Two",
    }


def test_split_titles_and_repeated_performers() -> None:
    response = cdtext_response(
        cdtext_block(
            (
                (0x80, 0, 0, b"Album\0One\0Tw"),
                (0x80, 2, 2, b"o\0"),
                (0x81, 0, 0, b"Group\0Artist"),
                (0x81, 1, 6, b"\0\t\0"),
            )
        )
    )
    assert _values(response) == {
        (0, "TITLE"): "Album",
        (1, "TITLE"): "One",
        (2, "TITLE"): "Two",
        (0, "ARTIST"): "Group",
        (1, "ARTIST"): "Artist",
        (2, "ARTIST"): "Artist",
    }


def test_latin1_and_track_range_that_starts_after_one() -> None:
    response = cdtext_response(
        cdtext_block(
            ((0x80, 0, 0, b"Caf\xe9\0Un\0Deux"), (0x80, 4, 4, b"\0")),
            first=3,
            last=4,
        )
    )
    values = _values(response, tracks=(1, 2, 3, 4, 5))
    assert values == {(0, "TITLE"): "Café", (3, "TITLE"): "Un", (4, "TITLE"): "Deux"}


def test_ascii_and_ms_jis_language_blocks_stay_separate() -> None:
    latin = cdtext_block(((0x80, 0, 0, b"Album\0One\0"),), code=1)
    japanese = cdtext_block(
        (
            # 日本語日本語 fills a pack; the double null begins the next one.
            (0x80, 0, 0x80, bytes.fromhex("93fa967b8cea93fa967b8cea")),
            (0x80, 0, 0x86, bytes.fromhex("000093fa967b000009090000")),
        ),
        number=1,
        code=0x80,
        language=0x69,
    )
    result = parse_cd_text(cdtext_response(latin, japanese), (1, 2))
    assert result.issues == ()
    assert [(block.number, block.language) for block in result.blocks] == [
        (0, 9),
        (1, 0x69),
    ]
    assert [field.value for field in result.blocks[1].fields] == [
        "日本語日本語",
        "日本",
        "日本",
    ]


def test_supported_fields_and_identifiers() -> None:
    specs = (
        (0x82, 1, 0, b"Writer\0"),
        (0x83, 1, 0, b"Composer\0"),
        (0x84, 1, 0, b"Arranger\0"),
        (0x85, 0, 0, b"Comment\0"),
        (0x86, 0, 0, b"Disc ID\0"),
        (0x87, 0, 0, b"\0\x0eJazz\0"),
        (0x8E, 0, 0, b"012345678901"),
        (0x8E, 0, 12, b"2\0usabc24000"),
        (0x8E, 1, 10, b"01\0\0"),
    )
    assert _values(cdtext_response(cdtext_block(specs))) == {
        (1, "LYRICIST"): "Writer",
        (1, "COMPOSER"): "Composer",
        (1, "ARRANGER"): "Arranger",
        (0, "COMMENT"): "Comment",
        (0, "DISC_ID"): "Disc ID",
        (0, "GENRE"): "Jazz",
        (0, "BARCODE"): "0123456789012",
        (1, "ISRC"): "USABC2400001",
    }


@pytest.mark.parametrize("repeat_prefix", [False, True])
def test_genre_continuations_support_both_prefix_conventions(
    repeat_prefix: bool,
) -> None:
    tail = b"music\0"
    if repeat_prefix:
        tail = b"\0\x0e" + tail
    response = cdtext_response(
        cdtext_block(((0x87, 0, 0, b"\0\x0eVery jazzy"), (0x87, 0, 10, tail)))
    )
    assert _values(response) == {(0, "GENRE"): "Very jazzymusic"}


def test_binary_genre_without_description() -> None:
    response = cdtext_response(cdtext_block(((0x87, 0, 0, b"\0\x0e"),)))
    assert _values(response) == {(0, "GENRE"): "Jazz"}


def test_long_continuation_uses_saturated_character_position() -> None:
    response = cdtext_response(
        cdtext_block(
            (
                (0x80, 1, 0, b"abcdefghijkl"),
                (0x80, 1, 12, b"mnopqrstuvwx"),
                (0x80, 1, 15, b"yz\0"),
            )
        )
    )
    assert _values(response) == {(1, "TITLE"): "abcdefghijklmnopqrstuvwxyz"}


@pytest.mark.parametrize(
    "bad_specs, code, message",
    [
        (((0x80, 0, 0, b"Album\0"),), 2, "unsupported character"),
        (((0x80, 0, 0, b"Caf\xe9\0"),), 1, "invalid for its character"),
        (((0x80, 1, 0, b"abcdefghijkl"),), 0, "terminating null"),
        (((0x80, 0, 2, b"Album\0"),), 0, "no preceding text"),
        (((0x80, 1, 0, b"\t\0"),), 0, "no preceding track"),
        (((0x80, 1, 0, b"\0\t\0"),), 0, "empty track"),
        (((0x80, 3, 0, b"Three\0"),), 0, "outside its block"),
        (((0x80, 2, 0, b"Two\0Three\0"),), 0, "beyond the block"),
        (((0x80, 1, 0, b"A\nB\0"),), 0, "control character"),
        (((0x80, 0, 0x80, b"AB\0\0"),), 0, "incompatible character"),
        (((0x86, 1, 0, b"Wrong\0"),), 0, "identification"),
    ],
)
def test_bad_text_block_does_not_hide_other_language(
    bad_specs: tuple[Spec, ...],
    code: int,
    message: str,
) -> None:
    good = cdtext_block(((0x80, 0, 0, b"Good\0"),))
    bad = cdtext_block(bad_specs, number=1, code=code)
    result = parse_cd_text(cdtext_response(good, bad), (1, 2))
    assert len(result.blocks) == 1
    assert result.blocks[0].number == 0
    assert len(result.issues) == 1
    assert message in result.issues[0]


def test_bad_identifiers_are_omitted_without_discarding_titles() -> None:
    response = cdtext_response(
        cdtext_block(((0x80, 1, 0, b"Song\0"), (0x8E, 0, 0, b"bogus\0wrong\0")))
    )
    result = parse_cd_text(response, (1, 2))
    assert [field.value for field in result.blocks[0].fields] == ["Song"]
    assert len(result.issues) == 2


def test_identifier_repeat_marker_preserves_the_previous_recording_code() -> None:
    response = cdtext_response(
        cdtext_block(
            (
                (0x8E, 1, 0, b"USABC2400001"),
                (0x8E, 1, 12, b"\0\t\0"),
            )
        )
    )
    assert _values(response) == {
        (1, "ISRC"): "USABC2400001",
        (2, "ISRC"): "USABC2400001",
    }


def test_binary_toc_is_not_metadata_and_private_fields_are_reported() -> None:
    response = cdtext_response(
        cdtext_block(
            ((0x80, 0, 0, b"Album\0"), (0x88, 0, 0, b"\xff" * 12), (0x8D, 0, 0, b"X"))
        )
    )
    result = parse_cd_text(response, (1, 2))
    assert [field.value for field in result.blocks[0].fields] == ["Album"]
    assert "private field" in result.issues[0]


@pytest.mark.parametrize("disc_id", [b"ABC\x1fDEF", b"\t", b"ABC\x7fDEF"])
def test_nondisplayable_disc_identification_is_omitted_with_an_issue(
    disc_id: bytes,
) -> None:
    response = cdtext_response(
        cdtext_block(((0x80, 0, 0, b"Album\0Song\0"), (0x86, 0, 0, disc_id + b"\0")))
    )
    result = parse_cd_text(response, (1, 2))
    assert len(result.blocks) == 1
    assert [(field.name, field.value) for field in result.blocks[0].fields] == [
        ("TITLE", "Album"),
        ("TITLE", "Song"),
    ]
    assert len(result.issues) == 1
    assert "non-displayable disc identification" in result.issues[0]


@pytest.mark.parametrize(
    "damage", ["crc", "sequence", "counts", "last", "parts", "range"]
)
def test_integrity_errors_reject_only_affected_block(damage: str) -> None:
    good = cdtext_block(((0x80, 0, 0, b"Good\0"),))
    bad = bytearray(cdtext_block(((0x80, 0, 0, b"Bad\0"),), number=1))
    if damage == "crc":
        bad[4] ^= 1
    else:
        pack_start = 18
        if damage == "sequence":
            bad[pack_start + 2] = 0
        elif damage == "counts":
            bad[pack_start + 8] += 1
        elif damage == "last":
            pack_start = 36
            bad[pack_start + 13] += 1
        elif damage == "parts":
            bad[pack_start + 1] = 1
        else:
            bad[pack_start + 6] = 3
        bad[pack_start + 16 : pack_start + 18] = cdtext_crc(
            bytes(bad[pack_start : pack_start + 16])
        )

    result = parse_cd_text(cdtext_response(good, bytes(bad)), (1, 2))
    assert [block.number for block in result.blocks] == [0]
    assert any("CD-Text block 1:" in issue for issue in result.issues)
    if damage == "crc":
        assert any("CRC check" in issue for issue in result.issues)


@pytest.mark.parametrize("target_block", [0, 1, 7])
def test_crc_failure_does_not_trust_the_damaged_block_selector(
    target_block: int,
) -> None:
    damaged = bytearray(cdtext_block(((0x80, 0, 0, b"Bad\0"),), number=2))
    damaged[3] = target_block << 4
    good = cdtext_block(((0x80, 0, 0, b"Good\0"),), number=target_block)

    result = parse_cd_text(cdtext_response(bytes(damaged), good), (1, 2))
    assert [block.number for block in result.blocks] == [target_block]
    assert [field.value for field in result.blocks[0].fields] == ["Good"]
    assert any("CRC check" in issue for issue in result.issues)
    assert any("CD-Text block 2:" in issue for issue in result.issues)


def test_a_response_containing_only_bad_crc_packs_is_not_reported_as_absent() -> None:
    damaged = bytearray(_pack(0x80, 0, 0, 0, b"Album\0"))
    damaged[3] ^= 0x10

    result = parse_cd_text(cdtext_response(bytes(damaged)), (1, 2))
    assert not result.blocks
    assert len(result.issues) == 1
    assert "CRC check" in result.issues[0]


@pytest.mark.parametrize(
    "response",
    [
        b"",
        b"\0\0\0\0",
        bytes.fromhex("00140000"),
        bytes.fromhex("0003000000"),
        bytes(65536),
    ],
)
def test_invalid_outer_framing_raises(response: bytes) -> None:
    with pytest.raises(ValueError):
        parse_cd_text(response, (1, 2))


def test_missing_size_information_never_becomes_absent_metadata() -> None:
    result = parse_cd_text(cdtext_response(_pack(0x80, 0, 0, 0, b"Album\0")), (1, 2))
    assert not result.blocks
    assert result.issues


def test_all_eight_language_blocks_are_independently_usable() -> None:
    response = cdtext_response(
        *(
            cdtext_block(((0x80, 0, 0, f"Album {number}\0".encode()),), number=number)
            for number in range(8)
        )
    )
    result = parse_cd_text(response, (1, 2))
    assert result.issues == ()
    assert [block.number for block in result.blocks] == list(range(8))


@pytest.mark.parametrize("tracks", [(), (2, 1), (1, 1), (0,), (100,)])
def test_invalid_toc_track_numbers(tracks: tuple[int, ...]) -> None:
    with pytest.raises(ValueError):
        parse_cd_text(bytes.fromhex("00020000"), tracks)


def test_response_cannot_exceed_the_cdtext_pack_limit() -> None:
    response = cdtext_response(_pack(0x80, 0, 0, 0, b"Album") * 2049)
    with pytest.raises(ValueError, match="pack limit"):
        parse_cd_text(response, (1, 2))


def response(fields: tuple[tuple[int, int, bytes], ...], *, number: int = 0) -> bytes:
    counts = Counter(kind for kind, _, _ in fields)
    counts[0x8F] = 3
    size = bytearray((0, 1, 1, 0))
    size.extend(counts[kind] for kind in range(0x80, 0x90))
    size.extend(bytes(16))
    size[20 + number] = len(fields) + 2
    size[28 + number] = 9 if number == 0 else 15
    specs = fields + tuple(
        (0x8F, part, bytes(size[part * 12 : (part + 1) * 12])) for part in range(3)
    )
    packs = []
    for sequence, (kind, track, data) in enumerate(specs):
        body = bytes((kind, track, sequence, number << 4)) + data.ljust(12, b"\0")
        crc = binascii.crc_hqx(body, 0) ^ 0xFFFF
        packs.append(body + crc.to_bytes(2, "big"))
    payload = b"\0\0" + b"".join(packs)
    return len(payload).to_bytes(2, "big") + payload


def test_nonprintable_disc_identification_does_not_discard_valid_titles() -> None:
    # libburn/doc/cdtext.txt: type 0x86 is text-and-binary, ASCII, and may
    # be non-printable. It must not invalidate ordinary title/performer text.
    data = response(
        (
            (0x80, 0, b"Album\0Song\0"),
            (0x86, 0, b"ABC\x1fDEF\0"),
        )
    )
    parsed = parse_cd_text(data, (1,))
    assert parsed.blocks
    values = {(f.track, f.name): f.value for f in parsed.blocks[0].fields}
    assert values[0, "TITLE"] == "Album"
    assert values[1, "TITLE"] == "Song"


def test_damaged_block_header_cannot_poison_a_complete_other_language() -> None:
    english = bytearray(response(((0x80, 0, b"Album\0Song\0"),)))
    # Use a short title so the second language has no continued strings.
    french = response(((0x80, 0, b"CD\0Air\0"),), number=1)
    # The block selector is itself covered by CRC. Its corrupt value must not
    # make a complete, CRC-valid block appear corrupt as well.
    english[7] ^= 0x10
    packs = bytes(english[4:]) + french[4:]
    wire = (len(packs) + 2).to_bytes(2, "big") + b"\0\0" + packs
    parsed = parse_cd_text(wire, (1,))
    assert [block.number for block in parsed.blocks] == [1]
    assert {f.value for f in parsed.blocks[0].fields} == {"CD", "Air"}
