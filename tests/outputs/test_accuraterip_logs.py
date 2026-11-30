"""Reference-derived AR wording and native confirmation/selection boundaries."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_accuraterip import DISC, digest, response

from openaudiocopy.core.jobs.model import (
    JobPhase,
    JobResult,
    PassResult,
    PassStatus,
    RunDetails,
    TrackResult,
    TrackStatus,
)
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, DriveInfo, TrackKind
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import AlbumMetadata, OutputMode
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.models.verification import (
    PressingMatch,
    PressingSearch,
    VerificationChecksum,
    VerificationMatch,
    VerificationReference,
    VerificationResult,
    VerificationStatus,
)
from openaudiocopy.core.planning.plan import ExtractionSettings
from openaudiocopy.core.verification.accuraterip.matching import match_track
from openaudiocopy.core.verification.accuraterip.records import parse_database
from openaudiocopy.core.verification.accuraterip.service import AccurateRipVerifier
from openaudiocopy.outputs.report_accuraterip import (
    accuraterip_summary,
    verification_lines,
)


def match(records: tuple[tuple[int, int, int], ...]) -> VerificationResult:
    database = parse_database(
        b"".join(response((record, (0, 0, 0))) for record in records), DISC
    )
    return match_track(database, 1, digest())


def test_only_positive_confidence_matches_receive_success_lines() -> None:
    result = match(((0, 0x1234, 0), (9, 0x5678, 0)))
    assert result.status == VerificationStatus.VERIFIED
    assert [(m.version, m.confidence) for m in result.matches] == [(1, 0), (2, 9)]
    assert verification_lines(result) == [
        "     Accurately ripped (confidence 9)  [00005678]  (AR v2)"
    ]


def test_missing_coverage_cannot_gain_a_success_line_from_numeric_match() -> None:
    database = parse_database(response(((9, 0x1234, 0), (0, 0, 0))), DISC)
    result = match_track(database, 1, digest(missing=1))
    assert result.status == VerificationStatus.INCOMPLETE
    assert result.coverage_complete is False
    assert result.calculated == (
        VerificationChecksum(1, 0x1234),
        VerificationChecksum(2, 0x5678),
    )
    assert verification_lines(result) == [
        "     Track not fully ripped for AccurateRip lookup"
    ]


def test_zero_crc_with_positive_confidence_is_still_reported_as_verified() -> None:
    database = parse_database(response(((4, 0, 0), (0, 0, 0))), DISC)
    result = match_track(database, 1, digest(v1=0))
    assert verification_lines(result) == [
        "     Accurately ripped (confidence 4)  [00000000]  (AR v1)"
    ]


def test_mismatch_keeps_calculations_and_unversioned_confirmed_references() -> None:
    result = match(((4, 0x1111, 0), (0, 0x2222, 0), (9, 0x1111, 0), (3, 0x3333, 0)))
    assert result.references == (
        VerificationReference(0x1111, 9),
        VerificationReference(0x3333, 3),
    )
    assert verification_lines(result) == [
        "     Cannot be verified as accurate",
        "     Calculated [00001234]  (AR v1)",
        "     Calculated [00005678]  (AR v2)",
        "     AccurateRip returned [00001111] (confidence 9)",
        "     AccurateRip returned [00003333] (confidence 3)",
    ]


def test_reference_display_is_bounded_without_dropping_manifest_results() -> None:
    result = match(tuple((1, 0x1000 + i, 0) for i in range(12)))
    assert len(result.references) == 12
    lines = verification_lines(result)
    assert sum("AccurateRip returned" in line for line in lines) == 8
    assert (
        lines[-1]
        == "     4 additional reference checksums are recorded in the manifest"
    )


def job(
    results: tuple[VerificationResult, ...],
    *,
    disc_tracks: int | None = None,
    operation: ExtractionOperation = ExtractionOperation.COPY,
) -> JobResult:
    count = disc_tracks or len(results)
    layout = DiscLayout(
        "log-fixture",
        tuple(
            DiscTrack(
                number, SectorAddress((number - 1) * 100), SectorAddress(number * 100)
            )
            for number in range(1, count + 1)
        ),
        SectorAddress(count * 100),
    )
    kind = ReadPass.TEST if operation == ExtractionOperation.TEST else ReadPass.COPY
    return JobResult(
        job_id="a" * 32,
        phase=JobPhase.COMPLETED,
        virtual_source=True,
        tracks=tuple(
            TrackResult(
                number=number,
                title=f"Track {number}",
                status=TrackStatus.WRITTEN,
                passes=(
                    PassResult(kind, PassStatus.COMPLETE, accuraterip=verification),
                ),
            )
            for number, verification in enumerate(results, 1)
        ),
        directory=Path("/audio"),
        operation=operation,
        details=RunDetails(
            version="0.1.0",
            started_at="2026-10-28T12:00:00+02:00",
            finished_at="2026-10-28T12:00:01+02:00",
            drive=DriveInfo("virtual", "Virtual drive", virtual=True),
            layout=layout,
            settings=ExtractionSettings(),
            album=AlbumMetadata("Album", "Artist"),
            output_mode=OutputMode.TRACKS,
        ),
    )


@pytest.mark.parametrize("operation", list(ExtractionOperation))
def test_two_confirmed_versions_count_as_one_verified_track(
    operation: ExtractionOperation,
) -> None:
    verified = match(((4, 0x1234, 0), (9, 0x5678, 0)))
    result = job((verified, verified), operation=operation)
    assert accuraterip_summary(result, include_tracks=False) == [
        "",
        "All tracks accurately ripped",
    ]
    partial = job((verified,), disc_tracks=2, operation=operation)
    assert accuraterip_summary(partial, include_tracks=False) == [
        "",
        "All selected tracks accurately ripped",
    ]


def at_another_pressing(
    result: VerificationResult, offset: int = 47
) -> VerificationResult:
    """Add a confirmed match at a shifted offset to a track's result."""
    search = PressingSearch(
        radius=2939,
        checked_offsets=5878,
        matches=(PressingMatch(offset_frames=offset, checksum=0xABCD, confidence=7),),
    )
    return replace(result, pressings=search)


def test_a_match_at_another_pressing_is_not_counted_as_accurately_ripped() -> None:
    verified = match(((9, 0x1234, 0),))
    shifted = at_another_pressing(match(((9, 0x9999, 0),)))
    assert shifted.status == VerificationStatus.MISMATCH

    assert verification_lines(shifted) == [
        "     Matches another pressing (confidence 7)  [0000ABCD]  "
        "(AR v1, offset +47 samples)"
    ]
    assert accuraterip_summary(job((shifted, shifted)), include_tracks=False) == [
        "",
        "All tracks match AccurateRip only at the offset of another pressing",
    ]
    assert accuraterip_summary(job((verified, shifted))) == [
        "",
        "AccurateRip summary",
        "",
        "Track  1  accurately ripped (confidence 9)  [00001234]  (AR v1)",
        "Track  2  matches another pressing (confidence 7)  [0000ABCD]  "
        "(AR v1, offset +47 samples)",
        "",
        " 1 track(s) accurately ripped",
        " 1 track(s) matching another pressing at a shifted offset",
        "",
        "All tracks match AccurateRip, some only at the offset of another pressing",
    ]


def test_a_shifted_match_beside_a_mismatch_does_not_suggest_an_unknown_pressing() -> (
    None
):
    shifted = at_another_pressing(match(((9, 0x9999, 0),)))
    mismatched = match(((9, 0x9999, 0),))

    text = accuraterip_summary(job((shifted, mismatched)), include_tracks=False)

    assert text == [
        "",
        " 1 track(s) matching another pressing at a shifted offset",
        " 1 track(s) could not be verified as accurate",
        "",
        "No tracks could be verified as accurate",
    ]


def test_a_track_verified_at_the_drive_offset_stays_accurately_ripped() -> None:
    # The same audio is often in the database for several pressings.
    both = at_another_pressing(match(((9, 0x1234, 0),)))

    assert accuraterip_summary(job((both,)), include_tracks=False) == [
        "",
        "All tracks accurately ripped",
    ]
    assert verification_lines(both) == [
        "     Accurately ripped (confidence 9)  [00001234]  (AR v1)",
        "     Matches another pressing (confidence 7)  [0000ABCD]  "
        "(AR v1, offset +47 samples)",
    ]


def test_unconfirmed_and_incomplete_results_are_not_aggregate_successes() -> None:
    zero_count = match(((0, 0x1234, 0),))
    result = job((match(((9, 0x1234, 0),)), zero_count))
    text = "\n".join(accuraterip_summary(result))
    assert "All tracks accurately ripped" not in text
    assert " 1 track(s) accurately ripped" in text
    assert " 1 track(s) with unconfirmed AccurateRip checksums" in text
    assert text.count("accurately ripped (confidence") == 1


def test_range_summary_uses_eac_inline_track_outcomes() -> None:
    verified = match(((9, 0x1234, 0),))
    absent = VerificationResult(VerificationStatus.ABSENT, coverage_complete=True)
    assert accuraterip_summary(job((verified, absent))) == [
        "",
        "AccurateRip summary",
        "",
        "Track  1  accurately ripped (confidence 9)  [00001234]  (AR v1)",
        "Track  2  not present in database",
        "",
        " 1 track(s) accurately ripped",
        " 1 track(s) not present in the AccurateRip database",
        "",
        "Some tracks could not be verified as accurate",
    ]


def test_cancelled_copy_does_not_fall_back_to_successful_test() -> None:
    verified = match(((9, 0x1234, 0),))
    result = job((verified,), operation=ExtractionOperation.TEST_COPY)
    track = replace(
        result.tracks[0],
        status=TrackStatus.CANCELLED,
        passes=(PassResult(ReadPass.TEST, PassStatus.COMPLETE, accuraterip=verified),),
    )
    result = replace(result, phase=JobPhase.CANCELLED, tracks=(track,))
    text = "\n".join(accuraterip_summary(result))
    assert (
        "Accurately ripped" not in text and "All tracks accurately ripped" not in text
    )
    assert " 1 track(s) canceled" in text


def test_partial_audio_pass_cannot_enter_verified_total() -> None:
    verified = match(((9, 0x1234, 0),))
    result = job((verified, verified))
    second = result.tracks[1]
    failed = replace(second.passes[0], status=PassStatus.FAILED)
    result = replace(
        result, tracks=(result.tracks[0], replace(second, passes=(failed,)))
    )
    text = "\n".join(accuraterip_summary(result))
    assert " 1 track(s) accurately ripped" in text
    assert " 1 track(s) not fully ripped for AccurateRip lookup" in text


def test_data_track_is_not_counted_as_unverified_audio() -> None:
    verified = match(((9, 0x1234, 0),))
    result = job((verified,), disc_tracks=2)
    assert result.details is not None
    layout = result.details.layout
    layout = replace(
        layout,
        tracks=(layout.tracks[0], replace(layout.tracks[1], kind=TrackKind.DATA)),
    )
    result = replace(result, details=replace(result.details, layout=layout))
    assert (
        accuraterip_summary(result, include_tracks=False)[-1]
        == "All tracks accurately ripped"
    )


def test_absent_and_unavailable_database_results_remain_distinct(
    tmp_path: Path,
) -> None:
    layout = job((VerificationResult(),)).details
    assert layout is not None
    path = tmp_path / "empty.bin"
    path.write_bytes(b"")
    verifier = AccurateRipVerifier(layout.layout, path, enabled=True)
    absent = verifier.verify(layout.layout.tracks[0], digest())
    assert absent.coverage_complete is True
    assert absent.calculated and not absent.references
    assert (
        "None of the tracks are present"
        in accuraterip_summary(job((absent,)), include_tracks=False)[-1]
    )
    missing = VerificationResult(VerificationStatus.UNAVAILABLE, "Service unavailable")
    assert "unavailable AccurateRip results" in "\n".join(
        accuraterip_summary(job((missing,)), include_tracks=False)
    )


def test_contradictory_verified_record_without_confirmations_is_not_successful() -> (
    None
):
    supplied = VerificationResult(
        VerificationStatus.VERIFIED,
        matches=(VerificationMatch(1, 0x1234, 0),),
    )
    assert verification_lines(supplied) == [
        "     AccurateRip: Incomplete; no confirmed match"
    ]
    assert "All tracks accurately ripped" not in "\n".join(
        accuraterip_summary(job((supplied,)))
    )
