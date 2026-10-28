"""Reference-bound vectors and independent cases for offline verification."""

import json
import struct
from dataclasses import replace
from itertools import permutations
from pathlib import Path

import pytest

from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackKind
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.pcm.accuraterip import AccurateRipChecksums, AccurateRipDigest
from openaudiocopy.core.verification.accuraterip.disc import AccurateRipDiscId, disc_id
from openaudiocopy.core.verification.accuraterip.matching import match_track
from openaudiocopy.core.verification.accuraterip.records import (
    AccurateRipDataError,
    parse_database,
)

REFERENCE = json.loads(
    (Path(__file__).parents[1] / "fixtures/accuraterip/reference.json").read_text()
)
DISC = AccurateRipDiscId(2, 0x12345678, 0x9ABCDEF0, 0x10203040)


@pytest.mark.parametrize("block_frames", [1, 587, 588, 589, 4096, 20000])
def test_fixed_checksum_vectors_across_buffer_sizes(
    block_frames: int,
) -> None:
    for vector in REFERENCE["checksums"]:
        pattern = bytes.fromhex(vector["pattern"])
        frames = vector["frames"]
        pcm = (pattern * ((frames * 4 + len(pattern) - 1) // len(pattern)))[
            : frames * 4
        ]
        checksum = AccurateRipChecksums(
            SampleFrameCount(frames),
            first=vector["first"],
            last=vector["last"],
        )

        for start in range(0, frames, block_frames):
            checksum.update(pcm[start * 4 : (start + block_frames) * 4])

        digest = checksum.digest()

        assert (digest.v1, digest.v2) == (vector["v1"], vector["v2"])


def test_literal_multiplication_carry_is_folded_per_sample() -> None:
    checksum = AccurateRipChecksums(SampleFrameCount(3), first=False, last=False)
    checksum.update(bytes.fromhex("ffffffff ffffffff ffffffff"))

    # Products: 0xffffffff, 0x1fffffffe, 0x2fffffffd.
    assert checksum.digest().v1 == 0xFFFFFFFA
    assert checksum.digest().v2 == 0xFFFFFFFD


def test_first_and_last_rules_keep_exactly_weight_2940_on_a_5880_frame_track() -> None:
    words = [0] * 5880
    words[2938], words[2939], words[2940] = 0xFFFFFFFF, 7, 0xFFFFFFFF
    checksum = AccurateRipChecksums(SampleFrameCount(5880), first=True, last=True)
    checksum.update(struct.pack("<5880I", *words))

    assert checksum.digest().v1 == checksum.digest().v2 == 20580
    assert checksum.digest().window == SampleRange(
        SampleFramePosition(2939), SampleFramePosition(2940)
    )


def test_padding_only_invalidates_verification_when_it_intersects_hashed_samples() -> (
    None
):
    checksum = AccurateRipChecksums(SampleFrameCount(6000), first=True, last=True)
    checksum.update(bytes(2939 * 4), observed=False)
    checksum.update(bytes.fromhex("01000000") * 121)
    checksum.update(bytes(2940 * 4), observed=False)

    assert checksum.digest().complete
    assert checksum.digest().missing_frames == 0

    checksum = AccurateRipChecksums(SampleFrameCount(6000), first=True, last=True)
    checksum.update(bytes(2940 * 4), observed=False)
    checksum.update(bytes((6000 - 2940) * 4))

    assert not checksum.digest().complete
    assert checksum.digest().missing_frames == 1


def test_checksum_rejects_partial_or_excess_input_without_mutating_state() -> None:
    checksum = AccurateRipChecksums(SampleFrameCount(1), first=False, last=False)

    with pytest.raises(ValueError, match="incomplete"):
        checksum.digest()

    with pytest.raises(ValueError, match="whole"):
        checksum.update(b"123")

    with pytest.raises(ValueError, match="beyond"):
        checksum.update(bytes(8))

    checksum.update(bytes.fromhex("01000000"))

    assert checksum.digest().v1 == checksum.digest().v2 == 1


def test_reference_disc_ids_include_data_tracks_only_in_cddb_component() -> None:
    for vector in REFERENCE["discs"]:
        starts, lead_out = vector["starts"], vector["lead_out"]
        tracks = tuple(
            DiscTrack(
                number,
                SectorAddress(start),
                SectorAddress(end),
                TrackKind.DATA if number in vector["data_tracks"] else TrackKind.AUDIO,
            )
            for number, (start, end) in enumerate(
                zip(starts, [*starts[1:], lead_out], strict=True), 1
            )
        )
        actual = disc_id(DiscLayout("reference", tracks, SectorAddress(lead_out)))

        assert actual == AccurateRipDiscId(
            vector["tracks"],
            vector["id1"],
            vector["id2"],
            vector["cddb"],
        )

    assert DISC.relative_path == "8/7/6/dBAR-002-12345678-9abcdef0-10203040.bin"


def response(
    records: tuple[tuple[int, int, int], ...], disc: AccurateRipDiscId = DISC
) -> bytes:
    # Deliberately use literal format strings, independently of parser constants.
    return struct.pack("<BIII", disc.tracks, disc.id1, disc.id2, disc.cddb) + b"".join(
        struct.pack("<BII", *record) for record in records
    )


def digest(
    v1: int = 0x1234, v2: int = 0x5678, *, missing: int = 0
) -> AccurateRipDigest:
    return AccurateRipDigest(
        v1,
        v2,
        SampleFrameCount(8),
        SampleRange(SampleFramePosition(0), SampleFramePosition(8)),
        SampleFrameCount(missing),
    )


def test_parser_skips_unrelated_blocks_and_preserves_matching_order() -> None:
    unrelated = replace(DISC, tracks=1, id1=0)
    data = response(((99, 0x1234, 99),), unrelated)
    data += response(((2, 0x1234, 0xDEAD), (5, 0x5678, 0xBEEF)))
    data += response(((9, 0x1234, 0), (7, 0x5678, 0)))
    database = parse_database(data, DISC)

    assert database.matching_blocks == 2
    assert [r.confidence for r in database.tracks[0]] == [2, 9]
    assert database.tracks[0][0].offset_checksum == 0xDEAD

    result = match_track(database, 1, digest())

    assert result.status == VerificationStatus.VERIFIED
    assert [(m.version, m.confidence) for m in result.matches] == [(1, 9)]

    result = match_track(database, 2, digest())

    assert [(m.version, m.confidence) for m in result.matches] == [(2, 7)]


def test_offset_checksum_field_never_counts_as_a_v2_match() -> None:
    database = parse_database(response(((8, 0x9999, 0x5678), (1, 1, 1))), DISC)

    assert match_track(database, 1, digest()).status == VerificationStatus.MISMATCH


@pytest.mark.parametrize("cut", range(1, 31))
def test_truncated_response_is_rejected_even_after_a_complete_matching_block(
    cut: int,
) -> None:
    complete = response(((2, 0x1234, 0), (3, 0x5678, 0)))

    with pytest.raises(AccurateRipDataError, match="Truncated"):
        parse_database(complete + complete[:cut], DISC)


def test_unknown_disc_zero_placeholders_and_incomplete_audio_are_distinct() -> None:
    empty = parse_database(b"", DISC)

    assert match_track(empty, 1, digest()).status == VerificationStatus.ABSENT

    zero = parse_database(response(((0, 0, 0), (0, 0, 0))), DISC)

    assert match_track(zero, 1, digest()).status == VerificationStatus.ABSENT

    matching = parse_database(response(((3, 0x1234, 0), (3, 0x5678, 0))), DISC)

    assert (
        match_track(matching, 1, digest(missing=1)).status
        == VerificationStatus.INCOMPLETE
    )
    assert match_track(matching, 1, digest(0, 0)).status == VerificationStatus.MISMATCH

    zero_confidence = parse_database(response(((0, 0x1234, 0), (0, 0, 0))), DISC)

    assert (
        match_track(zero_confidence, 1, digest()).status
        == VerificationStatus.INCOMPLETE
    )

    with pytest.raises(ValueError, match="ordinal"):
        match_track(matching, 0, digest())


@pytest.mark.parametrize("checksum", [0, 0x1234, 0x5678])
def test_confirmed_matches_are_independent_of_record_order_without_summing(
    checksum: int,
) -> None:
    for counts in permutations((0, 3, 9, 9)):
        data = b"".join(response(((count, checksum, 0), (0, 0, 0))) for count in counts)
        result = match_track(parse_database(data, DISC), 1, digest(checksum, checksum))

        assert result.status == VerificationStatus.VERIFIED
        assert [(m.version, m.checksum, m.confidence) for m in result.matches] == [
            (1, checksum, 9),
            (2, checksum, 9),
        ]


def test_calculated_zero_from_nonsilent_pcm_can_verify() -> None:
    checksum = AccurateRipChecksums(SampleFrameCount(2), first=False, last=False)
    # 0xfffffffe * 1 + 1 * 2 = 2**32; neither product has a high-word carry.
    checksum.update(bytes.fromhex("feffffff 01000000"))
    actual = checksum.digest()

    assert actual.complete and actual.v1 == actual.v2 == 0

    confirmed = parse_database(response(((9, 0, 0), (0, 0, 0))), DISC)

    assert match_track(confirmed, 1, actual).status == VerificationStatus.VERIFIED

    missing = replace(actual, missing_frames=SampleFrameCount(1))

    assert match_track(confirmed, 1, missing).status == VerificationStatus.INCOMPLETE

    placeholder = parse_database(response(((0, 0, 0), (0, 0, 0))), DISC)

    assert match_track(placeholder, 1, actual).status == VerificationStatus.ABSENT


def test_zero_confidence_records_cannot_establish_a_mismatch() -> None:
    database = parse_database(response(((0, 0x9876, 0), (0, 0, 0))), DISC)

    assert match_track(database, 1, digest()).status == VerificationStatus.ABSENT

    confirmed_zero = parse_database(response(((9, 0, 0), (0, 0, 0))), DISC)

    assert (
        match_track(confirmed_zero, 1, digest()).status == VerificationStatus.MISMATCH
    )


def test_invalid_record_count_is_rejected() -> None:
    for count in (0, 100, 255):
        with pytest.raises(AccurateRipDataError, match="count"):
            parse_database(struct.pack("<BIII", count, 0, 0, 0), DISC)
