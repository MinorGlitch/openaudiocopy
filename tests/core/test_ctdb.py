"""CTDB mathematics checked against fixed vectors and independent scalar windows."""

import base64
import struct
import zlib
from dataclasses import replace

import pytest
from fixtures.ctdb.helpers import REFERENCE, drive, pcm, response

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.core.verification.ctdb.disc import CTDBDisc, disc_geometry
from openaudiocopy.core.verification.ctdb.matching import match_disc
from openaudiocopy.core.verification.ctdb.model import CTDBPassResult
from openaudiocopy.core.verification.ctdb.records import parse_database


@pytest.mark.parametrize("index", range(3))
@pytest.mark.parametrize("block", [1, 137, 4096])
def test_original_ctdb_crc_syndrome_and_tocid(index: int, block: int) -> None:
    row = REFERENCE["rows"][index]
    disc = disc_geometry(drive(index).layout)
    assert disc.identifier == row["tocid"]
    source = pcm(row["sectors"], row["pregap"])[row["pregap"] * 2352 :]
    accumulator = CTDBAccumulator(disc)
    for position in range(0, len(source), block * 4):
        accumulator.update(
            disc.start_sector * 588 + position // 4,
            source[position : position + block * 4],
            observed=True,
        )
    for expected in row["checks"]:
        offset = expected["offset"]
        assert f"{accumulator.crc(offset):08X}" == expected["crc32"]
        assert accumulator.syndrome(offset) == struct.unpack(
            "<16H", base64.b64decode(expected["syndrome"])
        )
        begin, end = 5880 + offset, disc.window_end + offset
        assert accumulator.crc(offset) == zlib.crc32(source[begin * 4 : end * 4])
    assert len(accumulator._prefix) <= 4 * 5880 + 2
    assert len(accumulator._pending) < 5880 * 4


@pytest.mark.parametrize("offset", [-5879, -1, 0, 1, 5879])
def test_offset_matching_requires_crc_and_signature(offset: int) -> None:
    disc = disc_geometry(drive().layout)
    accumulator = CTDBAccumulator(disc)
    accumulator.update(0, pcm(83), observed=True)
    database = parse_database(response(offset=offset), disc)
    initial = CTDBPassResult(
        kind=ReadPass.COPY, status=VerificationStatus.UNAVAILABLE, detail="fixture"
    )
    result = match_disc(accumulator, database, initial, CancellationToken())
    assert result.status == VerificationStatus.VERIFIED
    assert result.matches[0].offset_frames == offset
    altered = replace(
        database, entries=(replace(database.entries[0], syndrome=(0,) * 16),)
    )
    assert (
        match_disc(accumulator, altered, initial, CancellationToken()).status
        == VerificationStatus.MISMATCH
    )


def test_silence_and_multiple_offsets_do_not_establish_a_drive_correction() -> None:
    disc = CTDBDisc(0, (0,), 40)
    audio = CTDBAccumulator(disc)
    audio.update(0, bytes(disc.frames * 4), observed=True)
    payload = response().replace(b"0:20:83", b"0:40")
    database = parse_database(payload, disc)
    database = replace(
        database,
        entries=(replace(database.entries[0], crc32=audio.crc(0), syndrome=(0,) * 16),),
    )
    initial = CTDBPassResult(
        kind=ReadPass.COPY, status=VerificationStatus.UNAVAILABLE, detail="fixture"
    )
    result = match_disc(audio, database, initial, CancellationToken())
    assert result.status == VerificationStatus.VERIFIED
    assert result.matches[0].offset_frames is None


@pytest.mark.parametrize("missing", [0, 6000, 83 * 588 - 1])
def test_unobserved_padding_never_becomes_matching_results(missing: int) -> None:
    disc = disc_geometry(drive().layout)
    source = pcm(83)
    audio = CTDBAccumulator(disc)
    audio.update(0, source[: missing * 4], observed=True)
    audio.update(missing, source[missing * 4 : (missing + 1) * 4], observed=False)
    audio.update(missing + 1, source[(missing + 1) * 4 :], observed=True)
    result = match_disc(
        audio,
        parse_database(response(), disc),
        CTDBPassResult(
            kind=ReadPass.COPY, status=VerificationStatus.UNAVAILABLE, detail="fixture"
        ),
        CancellationToken(),
    )
    expected = (
        VerificationStatus.INCOMPLETE
        if missing == 6000
        else VerificationStatus.VERIFIED
    )
    assert result.status == expected


def test_matching_is_order_independent_and_ignores_zero_confidence() -> None:
    disc = disc_geometry(drive().layout)
    audio = CTDBAccumulator(disc)
    audio.update(0, pcm(83), observed=True)
    database = parse_database(response(), disc)
    confirmed = database.entries[0]
    unconfirmed = replace(confirmed, identifier=99, confidence=0)
    initial = CTDBPassResult(
        kind=ReadPass.TEST, status=VerificationStatus.UNAVAILABLE, detail="fixture"
    )
    for entries in ((unconfirmed, confirmed), (confirmed, unconfirmed)):
        result = match_disc(
            audio, replace(database, entries=entries), initial, CancellationToken()
        )
        assert result.status == VerificationStatus.VERIFIED
        assert [match.entry_id for match in result.matches] == [42]
    result = match_disc(
        audio, replace(database, entries=(unconfirmed,)), initial, CancellationToken()
    )
    assert result.status == VerificationStatus.INCOMPLETE


def test_cancelled_search_stops() -> None:
    disc = disc_geometry(drive().layout)
    audio = CTDBAccumulator(disc)
    audio.update(0, pcm(83), observed=True)
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        match_disc(
            audio,
            parse_database(response(), disc),
            CTDBPassResult(
                kind=ReadPass.COPY, status=VerificationStatus.NOT_RUN, detail=""
            ),
            cancel,
        )


@pytest.mark.parametrize(
    "replacement",
    [
        (b'confidence="9"', b'confidence="-1"'),
        (b'stride="5880"', b'stride="10"'),
        (b"0:20:83", b"0:21:83"),
        (b"0:20:83", b"0:20:84"),
        (b'npar="16"', b'npar="0"'),
        (b"<ctdb ", b'<ctdb status="error" '),
        (b"<ctdb ", b'<!DOCTYPE ctdb [<!ENTITY x "bad">]><ctdb '),
    ],
)
def test_invalid_response_is_not_absence(replacement: tuple[bytes, bytes]) -> None:
    with pytest.raises(ValueError):
        parse_database(response().replace(*replacement), disc_geometry(drive().layout))


@pytest.mark.parametrize("index", range(3))
def test_legacy_parity_decodes_to_original_signature(index: int) -> None:
    disc = disc_geometry(drive(index).layout)
    for expected in REFERENCE["rows"][index]["checks"]:
        payload = response(index, expected["offset"]).replace(
            f'syndrome="{expected["syndrome"]}"'.encode(),
            f'parity="{expected["parity8"]}"'.encode(),
        )
        database = parse_database(payload, disc)
        assert (
            database.entries[0].syndrome
            == struct.unpack("<16H", base64.b64decode(expected["syndrome"]))[:8]
        )
