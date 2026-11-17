"""Independent boundary and acceptance checks from the CTDB core review."""

import base64
import random
import struct
import zlib

import pytest
from fixtures.ctdb.helpers import REFERENCE, drive, pcm, response

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.core.verification.ctdb.disc import CTDBDisc, disc_geometry
from openaudiocopy.core.verification.ctdb.matching import match_disc
from openaudiocopy.core.verification.ctdb.model import CTDBPassResult
from openaudiocopy.core.verification.ctdb.records import parse_database


def _polynomial_product(left: int, right: int) -> int:
    """Polynomial long multiplication, separate from the packed implementation."""
    product = 0
    for bit in range(16):
        if right & (1 << bit):
            product ^= left << bit

    for bit in range(30, 15, -1):
        if product & (1 << bit):
            product ^= 0x1100B << (bit - 16)

    return product


@pytest.mark.parametrize("sectors", [30, 31, 39, 40, 49, 99])
def test_short_program_windows_match_direct_pcm_calculations(sectors: int) -> None:
    disc = CTDBDisc(start_sector=17, offsets=(0,), sectors=sectors)
    source = random.Random(sectors).randbytes(disc.frames * 4)
    audio = CTDBAccumulator(disc)
    audio.update(disc.start_sector * 588, source, observed=True)

    for offset in (-5879, -588, -1, 0, 1, 588, 5879):
        start = 5880 + offset
        end = disc.window_end + offset
        assert audio.crc(offset) == zlib.crc32(source[start * 4 : end * 4])

        words = [
            struct.unpack_from("<H", source, position * 4)[0]
            for position in range(start, end, 5880)
        ]
        expected = []
        for exponent in range(16):
            value = 0
            for word in words:
                value = _polynomial_product(value, 1 << exponent) ^ word
            expected.append(value)

        assert audio.syndrome(offset) == tuple(expected)


@pytest.mark.parametrize("sectors", [30, 83])
def test_missing_intervals_invalidate_exactly_the_intersecting_windows(
    sectors: int,
) -> None:
    disc = CTDBDisc(start_sector=17, offsets=(0,), sectors=sectors)
    holes = (
        (0, 1),
        (1, 2),
        (5879, 5881),
        (11759, 11761),
        (disc.window_end, disc.window_end + 1),
        (disc.frames - 2, disc.frames),
    )
    for low, high in holes:
        audio = CTDBAccumulator(disc, syndrome_count=0)
        segments = (
            (0, low, True),
            (low, high, False),
            (high, disc.frames, True),
        )
        for start, end, observed in segments:
            audio.update(
                disc.start_sector * 588 + start,
                bytes((end - start) * 4),
                observed=observed,
            )

        for offset in range(-5879, 5880):
            start = 5880 + offset
            end = disc.window_end + offset
            assert audio.complete(offset) == (high <= start or low >= end)


def test_matching_signatures_do_not_override_a_different_crc() -> None:
    disc = disc_geometry(drive().layout)
    source = bytearray(pcm(83))
    # This right-channel word participates in the CRC but is outside the
    # sampled left-channel words used for the zero-offset lookup signature.
    source[(5880 + 5) * 4 + 2] ^= 1
    audio = CTDBAccumulator(disc)
    audio.update(0, bytes(source), observed=True)
    database = parse_database(response(), disc)
    assert audio.syndrome(0) == database.entries[0].syndrome
    assert audio.crc(0) != database.entries[0].crc32

    result = match_disc(
        audio,
        database,
        CTDBPassResult(
            kind=ReadPass.COPY, status=VerificationStatus.NOT_RUN, detail="fixture"
        ),
        CancellationToken(),
    )
    assert result.status == VerificationStatus.MISMATCH
    assert not result.matches


@pytest.mark.parametrize("offset", [-5879, 0, 5879])
def test_legacy_parity_records_match_shipped_algorithm_vectors(offset: int) -> None:
    row = REFERENCE["rows"][1]
    expected = next(check for check in row["checks"] if check["offset"] == offset)
    disc = disc_geometry(drive(1).layout)
    payload = response(index=1, offset=offset).replace(
        f'npar="16" stride="5880" syndrome="{expected["syndrome"]}"'.encode(),
        f'stride="5880" parity="{expected["parity8"]}"'.encode(),
    )
    database = parse_database(payload, disc)
    expected_syndrome = struct.unpack("<16H", base64.b64decode(expected["syndrome"]))
    assert database.entries[0].syndrome == expected_syndrome[:8]

    audio = CTDBAccumulator(disc, syndrome_count=8)
    source = pcm(row["sectors"], row["pregap"])[row["pregap"] * 2352 :]
    audio.update(disc.start_sector * 588, source, observed=True)
    result = match_disc(
        audio,
        database,
        CTDBPassResult(
            kind=ReadPass.COPY, status=VerificationStatus.NOT_RUN, detail="fixture"
        ),
        CancellationToken(),
    )
    assert result.status == VerificationStatus.VERIFIED
    assert result.matches[0].offset_frames == offset
