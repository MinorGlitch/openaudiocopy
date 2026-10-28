"""Prepared plans and C2 summaries stay specific to their immutable inputs."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_selected_extraction import indexed_drive

from openaudiocopy.core.extraction.secure.alignment import Candidate
from openaudiocopy.core.models.normalization import NormalizationSettings
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.planning import plan as planning


def test_c2_summary_retains_all_nonzero_warning_values() -> None:
    for flag in range(256):
        candidate = Candidate(bytes(16), bytes([0, flag, 0, 0]))
        assert candidate.has_c2 == bool(flag)
        assert not replace(candidate, c2=bytes(4)).has_c2
    assert not Candidate(bytes(16)).has_c2
    with pytest.raises(ValueError):
        Candidate(bytes(4), bytearray(1))  # type: ignore[arg-type]


def test_plan_replacement_recomputes_work_and_verification_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = indexed_drive()
    plan = planning.make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        planning.ExtractionSettings(use_accuraterip=False, use_ctdb=False),
    )
    verified = replace(plan, settings=replace(plan.settings, use_accuraterip=True))
    processed = replace(
        verified,
        operation=ExtractionOperation.TEST_COPY,
        normalization=NormalizationSettings(enabled=True),
    )
    partial = replace(verified, tracks=verified.tracks[:1])
    for item in (plan, verified, processed, partial):
        expected = sum(item.track_work(track) for track in item.tracks)
        assert item.total_work == expected
    assert processed.total_work > verified.total_work > partial.total_work

    def unplanned_check(*args: object) -> None:
        raise AssertionError("Immutable plan was revalidated in the reading loop")

    monkeypatch.setattr(planning, "verification_unavailable_reason", unplanned_check)
    monkeypatch.setattr(planning, "disc_geometry", unplanned_check)
    for item in (plan, verified, processed, partial):
        for _ in range(10):
            assert item.total_work == sum(item.track_work(t) for t in item.tracks)
