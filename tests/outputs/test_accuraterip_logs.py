"""EAC 1.8's AccurateRip lines and summary, with native facts kept apart."""

from dataclasses import replace
from pathlib import Path

import pytest
from support.accuraterip import DISC, digest, response

from openaudiocopy.core.jobs.model import (
    FilePassResult,
    JobPhase,
    JobResult,
    OutputFileResult,
    PassResult,
    PassStatus,
    RunDetails,
    TrackResult,
    TrackStatus,
)
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, DriveInfo
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import (
    AlbumMetadata,
    AudioFile,
    OutputMode,
    OutputSpan,
)
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    sector_position,
)
from openaudiocopy.core.models.verification import (
    PressingMatch,
    PressingSearch,
    VerificationChecksum,
    VerificationMatch,
    VerificationReference,
    VerificationResult,
    VerificationStatus,
)
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.plan import ExtractionSettings
from openaudiocopy.core.verification.accuraterip.matching import match_track
from openaudiocopy.core.verification.accuraterip.records import parse_database
from openaudiocopy.core.verification.accuraterip.service import AccurateRipVerifier
from openaudiocopy.outputs.report import result_text
from openaudiocopy.outputs.report_accuraterip import (
    AccurateRipCategory,
    AccurateRipOutcome,
    accuraterip_line,
    summary_lines,
    summary_track_line,
    track_outcome,
)

OPENAUDIOCOPY_SECTION = "\n---- OpenAudioCopy\n"
DIGEST = PcmDigest(SampleFrameCount(58800), "0123ABCD", "0" * 64)


def match(records: tuple[tuple[int, int, int], ...]) -> VerificationResult:
    database = parse_database(
        b"".join(response((record, (0, 0, 0))) for record in records), DISC
    )
    return match_track(database, 1, digest())


def job(
    results: tuple[VerificationResult, ...],
    *,
    operation: ExtractionOperation = ExtractionOperation.COPY,
    mode: OutputMode = OutputMode.TRACKS,
) -> JobResult:
    count = len(results)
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
    files = tuple(
        AudioFile(
            filename=f"{track.number:02d}.wav",
            session_number=1,
            spans=(
                OutputSpan(
                    track_number=track.number,
                    source=SampleRange(
                        sector_position(track.start), sector_position(track.end)
                    ),
                    file_start=SampleFramePosition(0),
                ),
            ),
        )
        for track in layout.tracks
    )
    if mode == OutputMode.RANGE:
        files = (
            AudioFile(
                filename="Range.wav",
                session_number=1,
                spans=tuple(
                    OutputSpan(
                        track_number=track.number,
                        source=SampleRange(
                            sector_position(track.start), sector_position(track.end)
                        ),
                        file_start=SampleFramePosition(sector_position(track.start)),
                    )
                    for track in layout.tracks
                ),
            ),
        )
    return JobResult(
        job_id="a" * 32,
        phase=JobPhase.COMPLETED,
        virtual_source=True,
        tracks=tuple(
            TrackResult(
                number=number,
                title=f"Track {number}",
                status=TrackStatus.WRITTEN,
                passes=tuple(
                    PassResult(
                        kind,
                        PassStatus.COMPLETE,
                        digest=DIGEST,
                        accuraterip=verification,
                    )
                    for kind in operation.passes
                ),
            )
            for number, verification in enumerate(results, 1)
        ),
        file_passes=tuple(
            FilePassResult(
                file=file,
                kind=kind,
                status=PassStatus.COMPLETE,
                digest=DIGEST,
                source_digest=DIGEST,
            )
            for file in files
            for kind in operation.passes
        ),
        outputs=tuple(
            OutputFileResult(
                path=Path("/audio") / file.filename,
                digest=DIGEST,
                track_numbers=tuple(span.track_number for span in file.spans),
                source_filename=file.filename,
            )
            for file in files
            if operation.writes_audio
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
            output_mode=mode,
            report_checksum=False,
        ),
    )


def outcome(verification: VerificationResult) -> AccurateRipOutcome | None:
    result = job((verification,))
    return track_outcome(result, result.tracks[0])


def line(verification: VerificationResult) -> str:
    found = outcome(verification)
    assert found is not None
    return accuraterip_line(found)


def native_section(text: str) -> str:
    """The OpenAudioCopy section, which follows every EAC line of the log."""
    return text.partition(OPENAUDIOCOPY_SECTION)[2]


def eac_body(text: str) -> str:
    return text.partition(OPENAUDIOCOPY_SECTION)[0]


def counts(**categories: int) -> tuple[AccurateRipOutcome, ...]:
    outcomes = []
    for name, count in categories.items():
        category = AccurateRipCategory[name.upper()]
        outcomes.extend(AccurateRipOutcome(0, category) for _ in range(count))
    return tuple(outcomes)


def test_only_positive_confidence_matches_receive_success_lines() -> None:
    result = match(((0, 0x1234, 0), (9, 0x5678, 0)))
    assert result.status == VerificationStatus.VERIFIED
    assert [(m.version, m.confidence) for m in result.matches] == [(1, 0), (2, 9)]
    assert line(result) == "     Accurately ripped (confidence 9)  [00005678]  (AR v2)"


def test_one_line_shows_version_two_unless_version_one_is_strictly_better() -> None:
    equal = match(((9, 0x1234, 0), (9, 0x5678, 0)))
    better_v1 = match(((12, 0x1234, 0), (9, 0x5678, 0)))

    assert line(equal) == ("     Accurately ripped (confidence 9)  [00005678]  (AR v2)")
    assert line(better_v1) == (
        "     Accurately ripped (confidence 12)  [00001234]  (AR v1)"
    )


def test_missing_coverage_cannot_gain_a_success_line_from_numeric_match() -> None:
    database = parse_database(response(((9, 0x1234, 0), (0, 0, 0))), DISC)
    result = match_track(database, 1, digest(missing=1))
    assert result.status == VerificationStatus.INCOMPLETE
    assert result.coverage_complete is False
    assert result.calculated == (
        VerificationChecksum(1, 0x1234),
        VerificationChecksum(2, 0x5678),
    )
    assert line(result) == "     Track not fully ripped for AccurateRip lookup"


def test_zero_crc_with_positive_confidence_is_still_reported_as_verified() -> None:
    database = parse_database(response(((4, 0, 0), (0, 0, 0))), DISC)
    result = match_track(database, 1, digest(v1=0))
    assert line(result) == "     Accurately ripped (confidence 4)  [00000000]  (AR v1)"


def test_mismatch_is_one_line_quoting_the_first_database_record() -> None:
    result = match(((4, 0x1111, 0), (0, 0x2222, 0), (9, 0x1111, 0), (3, 0x3333, 0)))
    assert result.references == (
        VerificationReference(0x1111, 9),
        VerificationReference(0x3333, 3),
    )
    assert line(result) == (
        "     Cannot be verified as accurate (confidence 9)  [00005678], "
        "AccurateRip returned [00001111]  (AR v2)"
    )

    first_listed = match(((3, 0x3333, 0), (9, 0x1111, 0)))
    assert first_listed.references[0] == VerificationReference(0x3333, 3)
    assert line(first_listed) == (
        "     Cannot be verified as accurate (confidence 3)  [00005678], "
        "AccurateRip returned [00003333]  (AR v2)"
    )


def test_every_reference_and_calculation_goes_to_the_native_section() -> None:
    result = match(((4, 0x1111, 0), (3, 0x3333, 0)))
    text = result_text(job((result,)))
    native = native_section(text)

    assert "Calculated [00001234]  (AR v1)" in native
    assert "Calculated [00005678]  (AR v2)" in native
    assert "AccurateRip returned [00001111] (confidence 4)" in native
    assert "AccurateRip returned [00003333] (confidence 3)" in native
    assert "Calculated" not in eac_body(text)
    assert eac_body(text).count("AccurateRip returned") == 1


def test_reference_display_is_bounded_without_dropping_manifest_results() -> None:
    result = match(tuple((1, 0x1000 + i, 0) for i in range(12)))
    assert len(result.references) == 12
    native = native_section(result_text(job((result,))))
    assert native.count("AccurateRip returned") == 8
    assert "4 additional reference checksums are recorded in the manifest" in native


def test_zero_confidence_and_absent_are_not_present_in_the_database() -> None:
    zero_count = match(((0, 0x1234, 0),))
    absent = VerificationResult(VerificationStatus.ABSENT, coverage_complete=True)
    expected = "     Track not present in AccurateRip database"

    assert zero_count.status == VerificationStatus.INCOMPLETE
    assert line(zero_count) == expected
    assert line(absent) == expected
    text = result_text(job((zero_count,)))
    assert "zero reported confirmations" in native_section(text)
    assert "zero reported confirmations" not in eac_body(text)


def test_summary_track_lines_use_the_inline_forms() -> None:
    assert summary_track_line(
        AccurateRipOutcome(
            1,
            AccurateRipCategory.ACCURATE,
            confidence=9,
            checksum=0x1234,
            version=2,
        )
    ) == ("Track  1  accurately ripped (confidence 9)  [00001234]  (AR v2)")
    assert summary_track_line(
        AccurateRipOutcome(
            12,
            AccurateRipCategory.MISMATCH,
            confidence=3,
            checksum=0x1234,
            database_checksum=0x9999,
            version=2,
        )
    ) == (
        "Track 12  cannot be verified as accurate (confidence 3)  [00001234], "
        "AccurateRip returned [00009999]  (AR v2)"
    )
    absent = AccurateRipOutcome(2, AccurateRipCategory.NOT_PRESENT)
    partial = AccurateRipOutcome(3, AccurateRipCategory.NOT_FULLY_RIPPED)
    cancelled = AccurateRipOutcome(4, AccurateRipCategory.CANCELED)
    assert summary_track_line(absent) == "Track  2  not present in database"
    assert summary_track_line(partial) == "Track  3  not ripped completely"
    assert summary_track_line(cancelled) == "Track  4  not ripped completely"


@pytest.mark.parametrize(
    ("outcomes", "errors", "expected"),
    [
        # A: every track accurate.
        (counts(accurate=3), False, ["All tracks accurately ripped"]),
        # B: none in the database.
        (
            counts(not_present=2),
            False,
            ["None of the tracks are present in the AccurateRip database"],
        ),
        # C: mismatches and nothing accurate.
        (
            counts(mismatch=2),
            False,
            [
                "No tracks could be verified as accurate",
                "You may have a different pressing from the one(s) in the database",
            ],
        ),
        (
            counts(mismatch=2),
            True,
            ["No tracks could be verified as accurate"],
        ),
        (
            counts(mismatch=1, not_present=1),
            False,
            [
                " 1 track(s) could not be verified as accurate",
                " 1 track(s) not present in the AccurateRip database",
                "",
                "No tracks could be verified as accurate",
                "You may have a different pressing from the one(s) in the database",
            ],
        ),
        (
            counts(mismatch=1, canceled=1),
            False,
            [
                " 1 track(s) could not be verified as accurate",
                " 1 track(s) canceled",
                "",
                "No tracks could be verified as accurate",
            ],
        ),
        (
            counts(mismatch=1, not_fully_ripped=1),
            False,
            [
                " 1 track(s) could not be verified as accurate",
                " 1 track(s) not fully ripped for AccurateRip lookup",
                "",
                "No tracks could be verified as accurate",
            ],
        ),
        # D: everything else.
        (counts(canceled=1), False, ["No tracks could be verified as accurate"]),
        (
            counts(accurate=1, not_present=1),
            False,
            [
                " 1 track(s) accurately ripped",
                " 1 track(s) not present in the AccurateRip database",
                "",
                "Some tracks could not be verified as accurate",
            ],
        ),
        (
            counts(accurate=1, mismatch=1),
            False,
            [
                " 1 track(s) accurately ripped",
                " 1 track(s) could not be verified as accurate",
                "",
                "Some tracks could not be verified as accurate",
            ],
        ),
        (
            counts(not_present=11, canceled=1),
            True,
            [
                "11 track(s) not present in the AccurateRip database",
                " 1 track(s) canceled",
                "",
                "No tracks could be verified as accurate",
            ],
        ),
    ],
)
def test_summary_follows_eac_cases(
    outcomes: tuple[AccurateRipOutcome, ...], errors: bool, expected: list[str]
) -> None:
    assert summary_lines(outcomes, errors=errors) == expected


@pytest.mark.parametrize("operation", list(ExtractionOperation))
def test_two_confirmed_versions_count_as_one_verified_track(
    operation: ExtractionOperation,
) -> None:
    verified = match(((4, 0x1234, 0), (9, 0x5678, 0)))
    text = result_text(job((verified, verified), operation=operation))

    assert "\n\n\nAll tracks accurately ripped\n\nNo errors occurred\n" in text
    assert text.count("Accurately ripped (confidence 9)  [00005678]  (AR v2)") == 2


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


def test_a_match_at_another_pressing_is_reported_only_in_the_native_section() -> None:
    verified = match(((9, 0x1234, 0),))
    shifted = at_another_pressing(match(((9, 0x9999, 0),)))
    assert shifted.status == VerificationStatus.MISMATCH

    text = result_text(job((verified, shifted)))
    body = eac_body(text)
    native = native_section(text)

    assert "Matches another pressing" not in body
    assert (
        "     Cannot be verified as accurate (confidence 9)  [00005678], "
        "AccurateRip returned [00009999]  (AR v2)"
    ) in body
    assert (
        " 1 track(s) accurately ripped\n"
        " 1 track(s) could not be verified as accurate\n"
        "\n"
        "Some tracks could not be verified as accurate\n"
    ) in body
    assert (
        "     Matches another pressing (confidence 7)  [0000ABCD]  "
        "(AR v1, offset +47 samples)"
    ) in native
    assert " 1 track(s) matching another pressing at a shifted offset" in native


def test_a_shifted_match_does_not_count_as_accurately_ripped() -> None:
    shifted = at_another_pressing(match(((9, 0x9999, 0),)))
    text = result_text(job((shifted, shifted)))
    body = eac_body(text)

    assert "All tracks accurately ripped" not in body
    assert (
        "No tracks could be verified as accurate\n"
        "You may have a different pressing from the one(s) in the database\n"
    ) in body
    assert " 2 track(s) matching another pressing" in native_section(text)


def test_a_track_verified_at_the_drive_offset_stays_accurately_ripped() -> None:
    # The same audio is often in the database for several pressings.
    both = at_another_pressing(match(((9, 0x1234, 0),)))
    text = result_text(job((both,)))

    assert "All tracks accurately ripped" in eac_body(text)
    assert "Matches another pressing (confidence 7)" in native_section(text)
    assert "matching another pressing at a shifted offset" not in text


def test_unconfirmed_results_are_not_aggregate_successes() -> None:
    zero_count = match(((0, 0x1234, 0),))
    text = eac_body(result_text(job((match(((9, 0x1234, 0),)), zero_count))))

    assert "All tracks accurately ripped" not in text
    assert " 1 track(s) accurately ripped" in text
    assert " 1 track(s) not present in the AccurateRip database" in text
    assert text.count("Accurately ripped (confidence") == 1


def test_range_summary_uses_eac_inline_track_outcomes() -> None:
    verified = match(((9, 0x1234, 0),))
    absent = VerificationResult(VerificationStatus.ABSENT, coverage_complete=True)
    text = result_text(job((verified, absent), mode=OutputMode.RANGE))

    assert (
        "\n \nAccurateRip summary\n \n"
        "Track  1  accurately ripped (confidence 9)  [00001234]  (AR v1)\n"
        "Track  2  not present in database\n"
        " \n"
        " 1 track(s) accurately ripped\n"
        " 1 track(s) not present in the AccurateRip database\n"
        "\n"
        "Some tracks could not be verified as accurate\n"
        "\n"
        "End of status report\n"
    ) in text


def test_cancelled_copy_does_not_fall_back_to_successful_test() -> None:
    verified = match(((9, 0x1234, 0),))
    result = job((verified,), operation=ExtractionOperation.TEST_COPY)
    track = replace(
        result.tracks[0],
        status=TrackStatus.CANCELLED,
        passes=(PassResult(ReadPass.TEST, PassStatus.COMPLETE, accuraterip=verified),),
    )
    result = replace(result, phase=JobPhase.CANCELLED, tracks=(track,))
    text = eac_body(result_text(result))

    assert "Accurately ripped" not in text
    assert "All tracks accurately ripped" not in text
    assert "     Copy aborted\n" in text
    assert "\n\nNo tracks could be verified as accurate\n" in text
    assert "There were errors" in text


def test_partial_audio_pass_counts_as_canceled() -> None:
    verified = match(((9, 0x1234, 0),))
    result = job((verified, verified))
    second = result.tracks[1]
    failed = replace(second.passes[0], status=PassStatus.FAILED)
    result = replace(
        result, tracks=(result.tracks[0], replace(second, passes=(failed,)))
    )
    text = result_text(result)

    assert " 1 track(s) accurately ripped" in text
    assert " 1 track(s) canceled" in text


def test_absent_and_unavailable_database_results_remain_distinct(
    tmp_path: Path,
) -> None:
    details = job((VerificationResult(),)).details
    assert details is not None
    path = tmp_path / "empty.bin"
    path.write_bytes(b"")
    verifier = AccurateRipVerifier(details.layout, path, enabled=True)
    absent = verifier.verify(details.layout.tracks[0], digest())
    assert absent.coverage_complete is True
    assert absent.calculated and not absent.references
    assert "None of the tracks are present in the AccurateRip database" in (
        result_text(job((absent,)))
    )

    missing = VerificationResult(VerificationStatus.UNAVAILABLE, "Service unavailable")
    assert outcome(missing) is None
    text = result_text(job((missing,)))
    assert "AccurateRip" not in eac_body(text)
    assert "Track  1\n     AccurateRip: Unavailable" in native_section(text)

    text = result_text(job((match(((9, 0x1234, 0),)), missing)))
    assert "All tracks accurately ripped" in eac_body(text)
    assert " 1 track(s) with unavailable AccurateRip results" in native_section(text)


def test_contradictory_verified_record_without_confirmations_is_not_successful() -> (
    None
):
    supplied = VerificationResult(
        VerificationStatus.VERIFIED,
        matches=(VerificationMatch(1, 0x1234, 0),),
    )
    assert line(supplied) == "     Track not present in AccurateRip database"
    text = result_text(job((supplied,)))
    assert "All tracks accurately ripped" not in text
    assert "AccurateRip: incomplete; no confirmed match" in native_section(text)
