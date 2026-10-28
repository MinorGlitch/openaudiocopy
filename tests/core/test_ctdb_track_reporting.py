"""CTDB log evidence from real verification and independent sliced-PCM CRCs."""

import zlib
from dataclasses import replace

import pytest
from fixtures.ctdb.helpers import drive, pcm, response

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.verification.ctdb.disc import (
    MAX_OFFSET,
    CTDBDisc,
    disc_geometry,
)
from openaudiocopy.core.verification.ctdb.model import CTDBDatabase, CTDBSnapshot
from openaudiocopy.core.verification.ctdb.records import NAMESPACE, parse_database
from openaudiocopy.core.verification.ctdb.service import CTDBVerifier
from openaudiocopy.core.verification.ctdb.tracks import TRACK_MAX_OFFSET, TrackCRCs
from openaudiocopy.core.verification.lookup import LookupStatus
from openaudiocopy.outputs.report_ctdb import ctdb_lines


def track_checksums(audio: bytes, disc: CTDBDisc, offset: int = 0) -> tuple[int, ...]:
    # Track CRC coverage excludes 5880 frames at the start of track 1;
    # trim 5880 + audio_length % 5880 at the end of the last audio track.
    boundaries = (5880, *(sector * 588 for sector in disc.offsets[1:]))
    ends = (*boundaries[1:], disc.frames - 5880 - disc.frames % 5880)
    return tuple(
        zlib.crc32(audio[(start + offset) * 4 : (end + offset) * 4])
        for start, end in zip(boundaries, ends, strict=True)
    )


def database(*, track_crcs: bool = True) -> CTDBDatabase:
    disc = disc_geometry(drive().layout)
    result = parse_database(response(), disc)
    if not track_crcs:
        return result
    return replace(
        result,
        entries=(
            replace(result.entries[0], track_crcs=track_checksums(pcm(83), disc)),
        ),
    )


def verifier(
    data: CTDBDatabase,
    passes: tuple[ReadPass, ...] = (ReadPass.COPY,),
) -> CTDBVerifier:
    return CTDBVerifier(
        drive().layout,
        (1, 2),
        passes,
        enabled=True,
        snapshot=CTDBSnapshot(data.disc, LookupStatus.AVAILABLE, "Fixture", data),
    )


@pytest.mark.parametrize("block", [1, 137, 4096])
@pytest.mark.parametrize("index", [0, 1, 2])
def test_track_crc_windows_match_independent_audio_slices(
    block: int, index: int
) -> None:
    layout = drive(index).layout
    disc = disc_geometry(layout)
    source = pcm(disc.sectors, disc.start_sector)[disc.start_sector * 2352 :]
    checksums = TrackCRCs(disc)
    for position in range(0, len(source), block * 4):
        checksums.update(
            disc.start_sector * 588 + position // 4,
            source[position : position + block * 4],
            observed=True,
        )
    for offset in (
        -MAX_OFFSET,
        -4000,
        -TRACK_MAX_OFFSET,
        0,
        TRACK_MAX_OFFSET,
        4000,
        MAX_OFFSET,
    ):
        assert tuple(checksums.crc(track, offset) for track in range(2)) == (
            track_checksums(source, disc, offset)
        )
    assert len(checksums._prefix) <= (len(disc.offsets) + 1) * (2 * MAX_OFFSET + 1)


def test_empty_database_response_is_absent_even_with_a_source_hash() -> None:
    disc = disc_geometry(drive().layout)
    data = parse_database(f'<ctdb xmlns="{NAMESPACE}"/>'.encode(), disc)
    checked = verifier(data)
    checked.update(ReadPass.COPY, 0, pcm(83), True)
    checked.finish(CancellationToken())
    result = checked.results()[0]
    assert result.status == VerificationStatus.ABSENT
    assert result.source_sha256 and result.database_entries == 0
    text = "\n".join(ctdb_lines((result,)))
    assert f"[CTDB TOCID: {disc.identifier}] disk not present in database" in text
    assert "] found" not in text
    assert "Accurately ripped" not in text


def test_per_track_matches_do_not_inherit_whole_disc_mismatch() -> None:
    data = database()
    reference = data.entries[0]
    data = replace(
        data,
        entries=(
            reference,
            replace(reference, identifier=43, confidence=4, crc32=0, track_crcs=(0, 0)),
            replace(reference, identifier=44, confidence=0),
        ),
    )
    changed = bytearray(pcm(83))
    changed[30 * 2352] ^= 1
    checked = verifier(data)
    checked.update(ReadPass.COPY, 0, bytes(changed), True)
    checked.finish(CancellationToken())
    result = checked.results()[0]
    assert result.status == VerificationStatus.MISMATCH
    assert result.total_confidence == 13
    first, second = result.tracks
    assert first.status == VerificationStatus.VERIFIED and first.confidence == 9
    assert first.matches[0].basis == "track_crc"
    assert second.status == VerificationStatus.MISMATCH and second.confidence == 0
    assert ctdb_lines((result,))[-3:] == [
        "Track | CTDB Status",
        "  1   | ( 9/13) Accurately ripped",
        "  2   | ( 0/13) No match",
    ]


@pytest.mark.parametrize("damage_second", [False, True])
def test_missing_track_samples_do_not_hide_other_track_evidence(
    damage_second: bool,
) -> None:
    checked = verifier(database())
    source = bytearray(pcm(83))
    if damage_second:
        source[30 * 2352] ^= 1
    source = bytes(source)
    checked.update(ReadPass.COPY, 0, source[: 6000 * 4], True)
    checked.update(ReadPass.COPY, 6000, source[6000 * 4 : 6001 * 4], False)
    checked.update(ReadPass.COPY, 6001, source[6001 * 4 :], True)
    checked.finish(CancellationToken())
    result = checked.results()[0]
    assert result.status == VerificationStatus.INCOMPLETE
    assert result.tracks[0].status == VerificationStatus.INCOMPLETE
    assert result.tracks[1].status == (
        VerificationStatus.MISMATCH if damage_second else VerificationStatus.VERIFIED
    )
    assert result.tracks[1].confidence == (0 if damage_second else 9)


def test_no_independent_track_checksums_does_not_localize_disc_mismatch() -> None:
    checked = verifier(database(track_crcs=False))
    changed = bytearray(pcm(83))
    changed[30 * 2352] ^= 1
    checked.update(ReadPass.COPY, 0, bytes(changed), True)
    checked.finish(CancellationToken())
    result = checked.results()[0]
    assert result.status == VerificationStatus.MISMATCH
    assert all(
        track.status == VerificationStatus.UNAVAILABLE for track in result.tracks
    )
    assert "Accurately ripped" not in "\n".join(ctdb_lines((result,)))


def test_whole_program_match_confirms_tracks_without_track_crc_records() -> None:
    checked = verifier(database(track_crcs=False))
    checked.update(ReadPass.COPY, 0, pcm(83), True)
    checked.finish(CancellationToken())
    result = checked.results()[0]
    assert all(track.status == VerificationStatus.VERIFIED for track in result.tracks)
    assert all(track.matches[0].basis == "program" for track in result.tracks)
    assert ctdb_lines((result,))[-3:] == [
        "Track | CTDB Status",
        "  1   | (9/9) Accurately ripped",
        "  2   | (9/9) Accurately ripped",
    ]


def test_no_positive_confidence_never_prints_verified_tracks() -> None:
    data = database()
    data = replace(data, entries=(replace(data.entries[0], confidence=0),))
    checked = verifier(data)
    checked.update(ReadPass.COPY, 0, pcm(83), True)
    checked.finish(CancellationToken())
    result = checked.results()[0]
    assert result.status == VerificationStatus.INCOMPLETE
    assert all(track.status == VerificationStatus.INCOMPLETE for track in result.tracks)
    assert "Accurately ripped" not in "\n".join(ctdb_lines((result,)))


def test_incomplete_pass_does_not_reuse_other_pass_track_evidence() -> None:
    checked = verifier(database(), (ReadPass.TEST, ReadPass.COPY))
    checked.update(ReadPass.TEST, 0, pcm(83), True)
    checked.update(ReadPass.COPY, 0, pcm(20), True)
    checked.finish(CancellationToken())
    tested, copied = checked.results()
    assert all(track.status == VerificationStatus.VERIFIED for track in tested.tracks)
    assert all(track.status == VerificationStatus.INCOMPLETE for track in copied.tracks)
    assert not any(track.matches for track in copied.tracks)


@pytest.mark.parametrize(
    "value", ["12345678", "12345678 xyz", "12345678 000000000", ""]
)
def test_invalid_track_crc_fields_fail_response_validation(value: str) -> None:
    payload = response().replace(b"<entry ", f'<entry trackcrcs="{value}" '.encode())
    with pytest.raises(ValueError, match="track checksums"):
        parse_database(payload, disc_geometry(drive().layout))


def test_track_crcs_are_retained_from_the_response() -> None:
    payload = response().replace(b"<entry ", b'<entry trackcrcs="01234567 89ABCDEF" ')
    assert parse_database(payload, disc_geometry(drive().layout)).entries[
        0
    ].track_crcs == (
        0x01234567,
        0x89ABCDEF,
    )
