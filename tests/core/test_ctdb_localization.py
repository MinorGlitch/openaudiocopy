"""Read-only log localization against frozen upstream recovery results."""

from dataclasses import replace

import pytest
from support.ctdb_repair import DISC, ORIGINAL, damage, drive, recovery, response

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.repair.ctdb.records import LANES, RecoveryRecord
from openaudiocopy.core.verification.ctdb.localization import (
    LocalizationBudget,
    RecoveryUnavailable,
)
from openaudiocopy.core.verification.ctdb.model import (
    CTDBEntry,
    CTDBPassResult,
    CTDBSnapshot,
)
from openaudiocopy.core.verification.ctdb.records import parse_database
from openaudiocopy.core.verification.ctdb.service import CTDBVerifier
from openaudiocopy.core.verification.lookup import LookupStatus
from openaudiocopy.outputs.report_ctdb import ctdb_lines, native_ctdb_notes
from openaudiocopy.outputs.report_native import NativeNotes
from openaudiocopy.outputs.report_paths import ReportPaths

REPAIR_ADVICE = (
    "If you are sure that your rip contains errors, you can use CUETools to repair it."
)


def native_text(result: CTDBPassResult) -> str:
    """The analysis notes that OpenAudioCopy's own section adds."""
    notes = NativeNotes()
    native_ctdb_notes((result,), ReportPaths(None), notes)
    return "\n".join(notes.section())


class Loader:
    def __init__(self) -> None:
        self.calls: list[int] = []

    def __call__(self, entry: CTDBEntry, cancel: CancellationToken) -> RecoveryRecord:
        cancel.check()
        self.calls.append(entry.identifier)
        return replace(recovery(), entry=entry)


def verifier(
    passes: tuple[ReadPass, ...] = (ReadPass.COPY,),
    entries: tuple[CTDBEntry, ...] | None = None,
) -> CTDBVerifier:
    database = parse_database(response(), DISC)
    if entries is not None:
        database = replace(database, entries=entries)
    return CTDBVerifier(
        drive().layout,
        (1, 2),
        passes,
        enabled=True,
        snapshot=CTDBSnapshot(DISC, LookupStatus.AVAILABLE, "Fixture", database),
    )


def test_localizes_original_channel_sample_positions_without_changing_reads() -> None:
    checked = verifier()
    source = damage()
    checked.update(ReadPass.COPY, 0, source, True)
    checked.finish(CancellationToken())
    original = checked.results()[0]
    loader = Loader()
    checked.localize(CancellationToken(), loader)
    result = checked.results()[0]

    assert loader.calls == [42]
    assert result.status == original.status == VerificationStatus.MISMATCH
    assert result.crc32 == original.crc32
    assert result.matches == original.matches == ()
    assert source == damage()
    assert [item.status for item in result.localization] == ["localized"]
    assert [t.differences[0].affected_samples for t in result.tracks] == [1, 4]
    # A recoverable record that outweighs every match gets the plugin's advice.
    assert ctdb_lines((result,), compatible=False)[-4:] == [
        "Track | CTDB Status",
        "  1   | (9/9) Differs in 1 samples @00:00:11",
        "  2   | (9/9) Differs in 4 samples @00:00:00,00:00:30-00:00:31,00:00:65",
        REPAIR_ADVICE,
    ]
    checked.localize(CancellationToken(), loader)
    assert loader.calls == [42]


def test_clean_tracks_gain_independent_parity_results() -> None:
    checked = verifier()
    checked.update(ReadPass.COPY, 0, damage((24000, 24001)), True)
    checked.finish(CancellationToken())
    checked.localize(CancellationToken(), Loader())
    result = checked.results()[0]
    first, second = result.tracks
    assert first.status == VerificationStatus.VERIFIED
    assert first.confidence == 9
    assert first.matches[0].basis == "recovery"
    assert first.differences == ()
    assert second.status == VerificationStatus.MISMATCH
    assert second.confidence == 0
    # Both channels of one frame are two samples in the plugin's report.
    assert second.differences[0].affected_samples == 2
    assert ctdb_lines((result,), compatible=False)[-3:] == [
        "  1   | (9/9) Accurately ripped",
        "  2   | (9/9) Differs in 2 samples @00:00:00",
        REPAIR_ADVICE,
    ]


def test_parity_download_is_shared_but_test_copy_results_is_independent() -> None:
    checked = verifier((ReadPass.TEST, ReadPass.COPY))
    checked.update(ReadPass.TEST, 0, damage((13000,)), True)
    checked.update(ReadPass.COPY, 0, damage((24001,)), True)
    checked.finish(CancellationToken())
    loader = Loader()
    checked.localize(CancellationToken(), loader)
    test, copy = checked.results()
    assert loader.calls == [42]
    assert test.tracks[0].differences[0].affected_samples == 1
    assert test.tracks[1].confidence == 9
    assert copy.tracks[0].confidence == 9
    assert copy.tracks[1].differences[0].affected_samples == 1


def test_clean_match_and_zero_confidence_need_no_parity_download() -> None:
    entry = recovery().entry
    checked = verifier(entries=(entry, replace(entry, identifier=43, confidence=0)))
    checked.update(ReadPass.COPY, 0, ORIGINAL, True)
    checked.finish(CancellationToken())
    loader = Loader()
    checked.localize(CancellationToken(), loader)
    result = checked.results()[0]
    assert loader.calls == []
    assert result.localization == ()
    assert all(track.confidence == 9 for track in result.tracks)


def test_missing_samples_cannot_become_localized_successes() -> None:
    checked = verifier()
    source = damage()
    checked.update(ReadPass.COPY, 0, source[: 12000 * 4], True)
    checked.update(ReadPass.COPY, 12000, source[12000 * 4 : 12001 * 4], False)
    checked.update(ReadPass.COPY, 12001, source[12001 * 4 :], True)
    checked.finish(CancellationToken())
    checked.localize(CancellationToken(), Loader())
    result = checked.results()[0]
    assert result.status == VerificationStatus.INCOMPLETE
    assert [item.status for item in result.localization] == ["unresolved"]
    assert all(not track.matches and not track.differences for track in result.tracks)
    assert ctdb_lines((result,), compatible=False) == []


def test_padding_outside_candidate_window_does_not_prevent_localization() -> None:
    checked = verifier()
    source = bytes(47 * 4) + damage()[: -47 * 4]
    checked.update(ReadPass.COPY, 0, source[: 47 * 4], False)
    checked.update(ReadPass.COPY, 47, source[47 * 4 :], True)
    checked.finish(CancellationToken())
    checked.localize(CancellationToken(), Loader())
    result = checked.results()[0]
    assert result.status == VerificationStatus.INCOMPLETE
    assert [item.status for item in result.localization] == ["localized"]
    assert sum(t.differences[0].affected_samples for t in result.tracks) == 5
    assert all(t.differences[0].offset_frames == 47 for t in result.tracks)


@pytest.mark.parametrize(
    "error", [RecoveryUnavailable("Offline"), ValueError("Invalid")]
)
def test_unavailable_or_invalid_recovery_remains_explicit(error: Exception) -> None:
    checked = verifier()
    checked.update(ReadPass.COPY, 0, damage(), True)
    checked.finish(CancellationToken())

    def unavailable(entry: CTDBEntry, cancel: CancellationToken) -> RecoveryRecord:
        raise error

    checked.localize(CancellationToken(), unavailable)
    result = checked.results()[0]
    assert result.status == VerificationStatus.MISMATCH
    assert result.localization[0].status == "unavailable"
    assert all(not track.matches and not track.differences for track in result.tracks)
    assert "recovery data was unavailable" in native_text(result)


@pytest.mark.parametrize(
    "budget",
    [LocalizationBudget(max_entries=1), LocalizationBudget(max_bytes=LANES * 16 * 2)],
)
def test_automatic_budget_prioritizes_confidence_and_reports_remaining_entries(
    budget: LocalizationBudget,
) -> None:
    entry = recovery().entry
    checked = verifier(entries=(replace(entry, identifier=41, confidence=1), entry))
    checked.update(ReadPass.COPY, 0, damage(), True)
    checked.finish(CancellationToken())
    loader = Loader()
    checked.localize(CancellationToken(), loader, budget=budget)
    result = checked.results()[0]
    assert loader.calls == [42]
    assert [(item.entry_id, item.status) for item in result.localization] == [
        (42, "localized"),
        (41, "limited"),
    ]
    assert result.total_confidence == 10
    assert "automatic limit reached" in native_text(result)


def test_cancellation_propagates_without_publishing_partial_localization() -> None:
    checked = verifier()
    checked.update(ReadPass.COPY, 0, damage(), True)
    checked.finish(CancellationToken())
    before = checked.results()

    def cancelling(entry: CTDBEntry, cancel: CancellationToken) -> RecoveryRecord:
        cancel.cancel()
        return recovery()

    with pytest.raises(JobCancelled):
        checked.localize(CancellationToken(), cancelling)
    assert checked.results() == before
