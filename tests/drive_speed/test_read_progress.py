"""Recovery measurements can guide speed changes, but cannot accept audio."""

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.models.recovery import (
    ReadObservation,
    RecoveryQuality,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)

from .policy_benchmark import Case, FixtureSession, Timing


def reader_for(
    case: Case,
) -> tuple[SecureReader, FixtureSession, list[ReadObservation]]:
    session = FixtureSession(case, Timing())
    observations: list[ReadObservation] = []
    reader = SecureReader(
        session,
        session.info,
        SampleRange(SampleFramePosition(0), SampleFramePosition(case.sectors * 588)),
        SecureSettings(quality=RecoveryQuality.LOW, bypass_cache=False),
        observe=observations.append,
        clock=session.clock,
    )
    return reader, session, observations


def test_recent_repeated_values_with_ambiguous_positions_are_not_usable_support() -> (
    None
):
    reader, _, observations = reader_for(
        Case("ambiguous_start", fault="omission", sectors=16, bad_sectors=(0,))
    )
    with pytest.raises(SecureReadError):
        reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

    assert observations[2].ordering_unresolved is True
    assert any(value.unresolved_frames == 0 for value in observations)
    assert all(value.recent_matching_reads == 0 for value in observations)
    assert all(not value.accepted for value in observations)


def test_full_recovery_accepts_when_placement_and_values_qualify() -> None:
    reader, session, observations = reader_for(
        Case("transient_read", fault="transient_error", sectors=16, bad_sectors=(0,))
    )
    result = reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

    assert result.pcm == session.pcm[:2352]
    assert observations[-1].accepted and observations[-1].attempt == 7
    pending = [value for value in observations[:-1] if value.unresolved_frames == 0]
    assert pending
    # Three matching values remove the value deficit, but full reconstruction
    # still requires six positioned originals. The seventh attempt supplies the
    # sixth original after the initial failed command.
    awaiting_order = [value for value in pending if value.independent_reads < 6]
    assert [value.independent_reads for value in awaiting_order] == [3, 4, 5]
    assert all(value.ordering_unresolved is True for value in awaiting_order)
    assert observations[-1].ordering_unresolved is False
    assert observations[-1].independent_reads == 6
    assert all(not value.accepted for value in pending)


def test_clean_confirmation_reports_support_without_an_extra_ordering_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("Clean confirmation needs no diagnostic reconstruction")

    monkeypatch.setattr(
        "openaudiocopy.core.extraction.secure.progress.check_recovery", unexpected
    )
    reader, session, observations = reader_for(Case("clean_confirmation", sectors=16))
    result = reader.read(SectorAddress(0), SectorCount(1), CancellationToken())

    assert result.pcm == session.pcm[:2352]
    assert [value.accepted for value in observations] == [False, True]
    assert observations[-1].attempt == 2
    assert observations[-1].recent_matching_reads == 2
    assert observations[-1].ordering_unresolved is False
