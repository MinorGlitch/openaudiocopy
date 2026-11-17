"""Repeated diagnostics must not redo unchanged failed comparisons."""

import random

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure import progress as progress_module
from openaudiocopy.core.extraction.secure.agreement import (
    AgreementAssessment,
    ReadAgreement,
)
from openaudiocopy.core.extraction.secure.alignment import Candidate
from openaudiocopy.core.extraction.secure.progress import ReadProgress
from openaudiocopy.core.extraction.secure.reconstruction import Reconstruction
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)

WANTED = SampleRange(SampleFramePosition(0), SampleFramePosition(64))
PCM = random.Random(443877).randbytes(WANTED.frames * 4)


def _reads(count: int) -> tuple[list[ReadBlock], list[Candidate]]:
    blocks = []
    candidates = []
    for index in range(count):
        pcm = bytearray(PCM)
        if index >= 6:
            pcm[index * 4] ^= 0x55
        blocks.append(
            ReadBlock("diagnostics", SectorAddress(0), bytes(pcm), index + 1, True)
        )
        candidates.append(Candidate(bytes(pcm)))
    return blocks, candidates


def observe(
    progress: ReadProgress,
    blocks: list[ReadBlock],
    candidates: list[Candidate],
    count: int,
    check: Reconstruction | None = None,
) -> AgreementAssessment:
    values = progress.assess(
        blocks[count - 1],
        candidates[count - 1],
        blocks[:count],
        candidates[:count],
        6,
        CancellationToken(),
        recovering=True,
        accepted_pcm=None,
    )
    if (
        check is None
        and values.comparison_pcm is not None
        and progress.needs_comparison(
            values.comparison_pcm, count, 6, values.minimum_support
        )
    ):
        check = progress_module.check_recovery(
            blocks[:count], candidates[:count], WANTED, None, CancellationToken()
        )
    if check is not None:
        progress.compared(
            check, count, 6, values.comparison_pcm, values.minimum_support
        )
    return values


def test_changing_damaged_reads_do_not_repeat_an_unchanged_failed_comparison(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []

    def rejected(*args: object, **kwargs: object) -> Reconstruction:
        calls.append(args)
        return Reconstruction(True, ReadAgreement(None, (WANTED,)))

    monkeypatch.setattr(progress_module, "check_recovery", rejected)
    progress = ReadProgress(WANTED, None)
    blocks, candidates = _reads(12)
    for count in range(7, 13):
        result = observe(progress, blocks, candidates, count)
        assert result.comparison_pcm == PCM
        assert progress.ordering_unresolved is True

    assert len(calls) == 1


def test_scheduled_rejection_replaces_earlier_success_without_another_comparison(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected(*args: object, **kwargs: object) -> Reconstruction:
        pytest.fail("The reader already supplied the current reconstruction")

    monkeypatch.setattr(progress_module, "check_recovery", unexpected)
    progress = ReadProgress(WANTED, None)
    blocks, candidates = _reads(8)
    for count, check in (
        (7, Reconstruction(True, ReadAgreement(PCM, ()))),
        (8, Reconstruction(True, ReadAgreement(None, (WANTED,)))),
    ):
        observe(progress, blocks, candidates, count, check)
        assert progress.ordering_unresolved is (count == 8)


def test_new_conflict_invalidates_success_without_rechecking_unchanged_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []

    def checked(*args: object, **kwargs: object) -> Reconstruction:
        calls.append(args)
        if len(calls) == 1:
            return Reconstruction(True, ReadAgreement(PCM, ()))
        return Reconstruction(True, ReadAgreement(None, (WANTED,)))

    monkeypatch.setattr(progress_module, "check_recovery", checked)
    progress = ReadProgress(WANTED, None)
    blocks, candidates = _reads(8)
    for count in (7, 8):
        observe(progress, blocks, candidates, count)

    assert len(calls) == 1
    assert progress.ordering_unresolved is None


def test_changed_majority_still_gets_a_new_ordering_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    changed = bytes((PCM[0] ^ 1,)) + PCM[1:]
    calls: list[int] = []

    def checked(
        observations: list[ReadBlock], *args: object, **kwargs: object
    ) -> Reconstruction:
        calls.append(len(observations))
        return Reconstruction(
            True, ReadAgreement(PCM if len(calls) == 1 else changed, ())
        )

    monkeypatch.setattr(progress_module, "check_recovery", checked)
    progress = ReadProgress(WANTED, None)
    blocks, candidates = _reads(8)
    for index in range(9):
        blocks.append(
            ReadBlock("diagnostics", SectorAddress(0), changed, index + 9, True)
        )
        candidates.append(Candidate(changed))

    for count in range(7, 18):
        observe(progress, blocks, candidates, count)

    # One two-read run check is diagnostic only; the changed all-read majority
    # also gets its own full comparison.
    assert calls == [7, 2, 17]
    assert progress.ordering_unresolved is False


def test_new_tie_invalidates_success_even_without_a_complete_positional_vote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    changed = bytes((PCM[0] ^ 1,)) + PCM[1:]
    calls: list[int] = []

    def checked(
        observations: list[ReadBlock], *args: object, **kwargs: object
    ) -> Reconstruction:
        calls.append(len(observations))
        return Reconstruction(True, ReadAgreement(PCM, ()))

    monkeypatch.setattr(progress_module, "check_recovery", checked)
    values = [PCM] * 6 + [changed] * 6 + [PCM, changed]
    blocks = [
        ReadBlock("diagnostics", SectorAddress(0), value, index + 1, True)
        for index, value in enumerate(values)
    ]
    candidates = [Candidate(value) for value in values]
    progress = ReadProgress(WANTED, None)
    for count in (13, 14):
        assessment = observe(progress, blocks, candidates, count)

    assert calls == [13]
    assert assessment.comparison_pcm is None
    assert progress.ordering_unresolved is None
