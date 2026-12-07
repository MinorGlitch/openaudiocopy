"""CTDB submission data, checked against the CUETools-derived reference data.

The reference checksums, parity samples and recovery record were produced by
the CUETools client's own calculations. A submission sends the same values in
the same encodings.
"""

import base64
import struct

import pytest
from support.ctdb import REFERENCE, drive, pcm, response, track_checksums
from support.ctdb_repair import DISC, ORIGINAL, RECOVERY

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.core.verification.ctdb.disc import disc_geometry, lookup_toc
from openaudiocopy.core.verification.ctdb.model import CTDBSnapshot
from openaudiocopy.core.verification.ctdb.records import parse_database
from openaudiocopy.core.verification.ctdb.service import CTDBVerifier
from openaudiocopy.core.verification.ctdb.submission import (
    CTDBSignature,
    ReplyStatus,
    SubmissionDetails,
    legacy_parity,
    parse_reply,
    recovery_file,
    submission_fields,
    submission_quality,
)
from openaudiocopy.core.verification.lookup import LookupStatus

CHECKS = [(row, check) for row in REFERENCE["rows"] for check in row["checks"]]


def words(text: str, count: int) -> tuple[int, ...]:
    return struct.unpack(f"<{count}H", base64.b64decode(text))


@pytest.mark.parametrize(("row", "check"), CHECKS)
def test_legacy_parity_is_the_reference_parity_sample(row: dict, check: dict) -> None:
    syndrome = words(check["syndrome"], 16)

    parity = legacy_parity(syndrome[:8])

    assert base64.b64encode(struct.pack("<8H", *parity)).decode() == check["parity8"]


def test_the_recovery_file_is_the_reference_recovery_record() -> None:
    audio = CTDBAccumulator(DISC, 16)
    audio.update(0, ORIGINAL, observed=True)

    assert recovery_file(audio, 0, 16) == RECOVERY
    # A smaller request holds the first coefficients of every lane.
    assert recovery_file(audio, 0, 8) == RECOVERY[: 8 * 11760 * 2]


def collecting_verifier(snapshot_response: bytes | None) -> CTDBVerifier:
    source = drive()
    disc = disc_geometry(source.layout)
    if snapshot_response is None:
        snapshot = CTDBSnapshot(disc, LookupStatus.ABSENT, "Disc absent")
    else:
        snapshot = CTDBSnapshot(
            disc,
            LookupStatus.AVAILABLE,
            "fixture",
            parse_database(snapshot_response, disc),
        )
    verifier = CTDBVerifier(
        source.layout,
        (1, 2),
        (ReadPass.COPY,),
        enabled=True,
        snapshot=snapshot,
        collect=True,
    )
    verifier.update(ReadPass.COPY, 0, pcm(83), True)
    verifier.finish(CancellationToken())
    return verifier


def test_a_disc_absent_from_ctdb_is_offered_as_a_new_entry() -> None:
    verifier = collecting_verifier(None)

    (planned,) = verifier.submissions(ReadPass.COPY, CancellationToken())

    check = next(c for c in REFERENCE["rows"][0]["checks"] if c["offset"] == 0)
    disc = disc_geometry(drive().layout)
    assert planned.confirm_entry is None and planned.offset == 0
    assert planned.read.toc == "0:20:83" == lookup_toc(drive().layout)
    assert planned.read.crc32 == int(check["crc32"], 16)
    assert planned.read.syndrome == words(check["syndrome"], 16)
    assert planned.read.track_crcs == track_checksums(pcm(83), disc)


def test_a_matching_entry_is_confirmed_at_its_offset() -> None:
    verifier = collecting_verifier(response(offset=100, identifier=77))

    (planned,) = verifier.submissions(ReadPass.COPY, CancellationToken())

    check = next(c for c in REFERENCE["rows"][0]["checks"] if c["offset"] == 100)
    assert planned.confirm_entry == 77
    assert planned.offset == 100
    assert planned.read.crc32 == int(check["crc32"], 16)
    assert verifier.newest_entry == 77


def test_an_entry_with_another_full_toc_is_not_confirmed() -> None:
    # Same audio program, but the entry was published with a data track.
    text = response(identifier=5).replace(b'toc="0:20:83"', b'toc="0:20:-12000:83"')

    with pytest.raises(ValueError):
        collecting_verifier(text)


def test_a_rip_without_a_live_lookup_has_nothing_to_send() -> None:
    source = drive()
    verifier = CTDBVerifier(
        source.layout, (1, 2), (ReadPass.COPY,), enabled=True, collect=True
    )
    verifier.update(ReadPass.COPY, 0, pcm(83), True)
    verifier.finish(CancellationToken())

    assert verifier.submissions(ReadPass.COPY, CancellationToken()) == ()


def test_unread_audio_has_nothing_to_send() -> None:
    source = drive()
    disc = disc_geometry(source.layout)
    verifier = CTDBVerifier(
        source.layout,
        (1, 2),
        (ReadPass.COPY,),
        enabled=True,
        snapshot=CTDBSnapshot(disc, LookupStatus.ABSENT, "Disc absent"),
        collect=True,
    )
    audio = pcm(83)
    verifier.update(ReadPass.COPY, 0, audio[:80_000], True)
    verifier.update(ReadPass.COPY, 20_000, audio[80_000:], False)
    verifier.finish(CancellationToken())

    assert verifier.submissions(ReadPass.COPY, CancellationToken()) == ()


def test_fields_follow_the_cuetools_client() -> None:
    read = CTDBSignature(
        toc="0:20:83",
        crc32=0xAE0BEBFF,
        track_crcs=(0x0000ABCD, 0xFFFFFFFF),
        syndrome=tuple(range(1, 17)),
    )
    details = SubmissionDetails(
        confidence=3, quality=100, user_id="user", drive_name="PLEXTOR - PX-716A"
    )

    fields = submission_fields(read, details, npar=16, newest_entry=42, confirm_entry=7)

    assert [name for name, _ in fields] == [
        "parity",
        "syndrome",
        "confirmid",
        "ctdb",
        "npar",
        "maxid",
        "toc",
        "crc32",
        "trackcrcs",
        "confidence",
        "userid",
        "quality",
        "drivename",
    ]
    values = dict(fields)
    # A signed decimal CRC and lower-case hexadecimal track CRCs.
    assert values["crc32"] == str(0xAE0BEBFF - 2**32)
    assert values["trackcrcs"] == "0000abcd ffffffff"
    assert words(values["syndrome"], 16) == tuple(range(1, 17))
    assert words(values["parity"], 8) == legacy_parity(tuple(range(1, 9)))
    assert values["ctdb"] == "2" and values["maxid"] == "42"

    upload = submission_fields(read, details, npar=8, newest_entry=0, recovery=True)
    assert upload[0] == ("parityfile", "1")
    assert len(base64.b64decode(dict(upload)["syndrome"])) == 16


@pytest.mark.parametrize(
    ("test_matches", "secure", "suspicious", "expected"),
    [
        (True, False, 9, 100),
        (None, True, 0, 100),
        (None, True, 4, 63),
        (False, True, 0, 49),
        (None, False, 0, 49),
    ],
)
def test_quality_follows_eacs_ctdb_plugin(
    test_matches: bool | None, secure: bool, suspicious: int, expected: int
) -> None:
    quality = submission_quality(
        test_matches=test_matches, secure=secure, suspicious=suspicious, sectors=83
    )

    assert quality == expected


def test_replies() -> None:
    namespace = 'xmlns="http://db.cuetools.net/ns/mmd-1.0#"'
    success = parse_reply(
        f'<ctdb {namespace} status="success" message="x has been submitted"/>'.encode()
    )
    needed = parse_reply(
        f'<ctdb {namespace} status="parity needed" message="parity needed" '
        'npar="16"/>'.encode()
    )
    refused = parse_reply(
        f'<ctdb {namespace} status="error" message="duplicate submission"/>'.encode()
    )

    assert success.status == ReplyStatus.SUCCESS
    assert success.message == "x has been submitted"
    assert (needed.status, needed.npar) == (ReplyStatus.PARITY_NEEDED, 16)
    assert refused.status == ReplyStatus.ERROR
    for invalid in (b"", b"<html/>", f'<ctdb {namespace} status="maybe"/>'.encode()):
        with pytest.raises(ValueError):
            parse_reply(invalid)
