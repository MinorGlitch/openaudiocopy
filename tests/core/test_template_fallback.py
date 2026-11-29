"""Bound template retries without replacing any already confirmed samples."""

import random
import struct
from dataclasses import replace
from unittest.mock import Mock

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure import fragments, reconstruction
from openaudiocopy.core.extraction.secure.agreement import ReadAgreement
from openaudiocopy.core.extraction.secure.fragments import WordRead
from openaudiocopy.core.extraction.secure.start_alignment import (
    StartAlignedReads,
    align_starts,
)
from openaudiocopy.core.extraction.secure.templates import (
    preserves_and_extends,
    rank_alternate_templates,
    rank_focused_templates,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)

WANTED = SampleRange(SampleFramePosition(0), SampleFramePosition(2352))


def _damaged_reads() -> tuple[bytes, list[ReadBlock]]:
    rng = random.Random(919253)
    original = rng.randbytes(5880 * 2)
    reads = []
    for index in range(16):
        pcm = bytearray(original)
        positions = range(900, 1900, 12) if index < 2 else (2200 + index * 11,)
        for word in positions:
            pcm[word * 2] ^= 0x5B
        reads.append(
            ReadBlock(
                "alternate-template", SectorAddress(0), bytes(pcm), index + 1, True
            )
        )
    return original[: WANTED.frames * 4], reads


@pytest.mark.parametrize("reverse", [False, True])
def test_one_alternate_template_recovers_a_damaged_reference(
    monkeypatch: pytest.MonkeyPatch,
    reverse: bool,
) -> None:
    expected, reads = _damaged_reads()
    # Isolate template retry; sparse exact islands can now finish the first pass.
    monkeypatch.setattr(fragments, "_matching_pieces", lambda *args: [])
    if reverse:
        reads.reverse()
    before = tuple(reads)
    calls = []
    original = reconstruction._reconstruct_aligned

    def record_call(
        blocks: list[ReadBlock],
        wanted: SampleRange,
        aligned: StartAlignedReads,
        required: int,
        cancel: CancellationToken,
        *,
        confirm_positioned: bool,
        prepare_candidate: bool = False,
    ) -> reconstruction._Attempt:
        result = original(
            blocks,
            wanted,
            aligned,
            required,
            cancel,
            confirm_positioned=confirm_positioned,
            prepare_candidate=prepare_candidate,
        )
        calls.append(result.result)
        return result

    monkeypatch.setattr(reconstruction, "_reconstruct_aligned", record_call)
    result = reconstruction.reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert len(calls) == 2
    assert calls[0].ordering_required
    assert calls[0].agreement.pcm is None
    assert result.agreement.pcm == expected
    assert preserves_and_extends(
        calls[0].agreement, result.agreement, CancellationToken()
    )
    assert tuple(reads) == before


def test_no_alternative_after_an_ordinary_positioned_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected, reads = _damaged_reads()
    reads = [replace(read, pcm=expected) for read in reads]

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("An ordinary positional result must not trigger a second template")

    monkeypatch.setattr(reconstruction, "rank_alternate_templates", unexpected)
    result = reconstruction.reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert not result.ordering_required


@pytest.mark.parametrize("dense_minority", [False, True])
def test_completed_baseline_is_not_replaced_by_frequency_or_sparse_scores(
    monkeypatch: pytest.MonkeyPatch,
    dense_minority: bool,
) -> None:
    rng = random.Random(2314100)
    words = 11760
    original = struct.pack(f"<{words}H", *(rng.randrange(65536) for _ in range(words)))
    probes = sorted({i * (words - 32) // 63 for i in range(64)})
    first, last = probes[5] + 34, probes[6] - 4
    reads = []
    for index in range(16):
        pcm = bytearray(original)
        if dense_minority:
            if index < 5:
                positions = (4200,)
            elif index < 9:
                positions = ()
            else:
                positions = range(1000, 2000, 24)
        elif index < 10:
            positions = (probes[20 + index] + 8,)
        else:
            positions = range(first, last, 12)
        for position in positions:
            pcm[position * 2] ^= 0x5B
        reads.append(
            ReadBlock(
                "template-regression", SectorAddress(0), bytes(pcm), index + 1, True
            )
        )

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("A completed baseline must not trigger a second template")

    monkeypatch.setattr(reconstruction, "rank_alternate_templates", unexpected)
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(words // 2))
    result = reconstruction.reconstruct(reads, wanted, None, 6, CancellationToken())

    assert result.agreement.pcm == original


def test_fragment_ranking_keeps_unplaced_reads_in_the_majority() -> None:
    _, blocks = _damaged_reads()
    cancel = CancellationToken()
    aligned = align_starts(blocks, WANTED, None, 6, cancel)
    assert aligned is not None

    assert (
        rank_alternate_templates(aligned.reads, WANTED.frames * 2, 32, 6, cancel) == ()
    )


def test_completed_constant_prefix_case_keeps_the_original_template(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # This fixed case formerly lost two frames when a scalar score changed the
    # template before reconstruction. Six damaged prefixes remain unplaced.
    rng = random.Random(812971)
    words = [rng.randrange(65536) for _ in range(5880)]
    words[:700] = [0] * 700
    expected = struct.pack("<5880H", *words)
    reads = []
    for index in range(16):
        values = words.copy()
        if index < 7:
            positions = range(900, 1900, 48)
        elif index < 11:
            positions = range(912, 1900, 24)
        elif index == 11:
            positions = range(912, 1900, 48)
        else:
            positions = (2200 + index * 7,)
        for position in positions:
            values[position] ^= 0x5B
        for _ in range(3):
            values[rng.randrange(100, 4700)] ^= rng.randrange(1, 65536)
        reads.append(
            ReadBlock(
                "constant-prefix-template",
                SectorAddress(0),
                struct.pack("<5880H", *values),
                index + 1,
                True,
            )
        )

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("The successful constant-prefix result must remain unchanged")

    monkeypatch.setattr(reconstruction, "rank_alternate_templates", unexpected)
    result = reconstruction.reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert result.agreement.pcm == expected[: WANTED.frames * 4]


def test_fragment_ranking_never_chooses_a_c2_marked_template() -> None:
    _, blocks = _damaged_reads()
    cancel = CancellationToken()
    aligned = align_starts(blocks, WANTED, None, 6, cancel)
    assert aligned is not None
    flagged = tuple(
        replace(read, flags=b"\x01" * read.words) for read in aligned.reads[1:]
    )

    assert (
        rank_alternate_templates(
            (aligned.reads[0], *flagged), WANTED.frames * 2, 16, 6, cancel
        )
        == ()
    )


def _agreement(
    missing: tuple[tuple[int, int], ...],
    *,
    changed: int | None = None,
) -> ReadAgreement:
    pcm = bytearray(struct.pack("<20i", *range(20)))
    if changed is not None:
        pcm[changed * 4] ^= 0x55
    return ReadAgreement.from_selection(
        bytes(pcm),
        tuple(
            SampleRange(SampleFramePosition(a), SampleFramePosition(b))
            for a, b in missing
        ),
    )


@pytest.mark.parametrize(
    ("missing", "changed", "accepted"),
    [
        (((6, 8), (13, 15)), None, True),
        ((), None, True),
        (((4, 10), (12, 16)), None, False),
        (((0, 1),), None, False),
        (((6, 8),), 18, False),
        (((6, 8),), 2, False),
    ],
)
def test_alternative_preserves_every_confirmed_coordinate_and_byte(
    missing: tuple[tuple[int, int], ...],
    changed: int | None,
    accepted: bool,
) -> None:
    baseline = _agreement(((4, 10), (12, 16)))
    alternative = _agreement(missing, changed=changed)

    assert preserves_and_extends(baseline, alternative, CancellationToken()) is accepted


def test_cancelled_template_search_and_adoption_do_not_return_results() -> None:
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        rank_alternate_templates((), 0, 0, 6, cancel)
    with pytest.raises(JobCancelled):
        preserves_and_extends(_agreement(((4, 10),)), _agreement(()), cancel)
    with pytest.raises(JobCancelled):
        rank_focused_templates((), (), 0, (), 0, 6, cancel)


def test_cancellation_during_template_search() -> None:
    class CancelInSearch(CancellationToken):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        def check(self) -> None:
            self.calls += 1
            if self.calls == 20:
                self.cancel()
            super().check()

    _, blocks = _damaged_reads()
    aligned = align_starts(blocks, WANTED, None, 6, CancellationToken())
    assert aligned is not None
    with pytest.raises(JobCancelled):
        rank_alternate_templates(
            aligned.reads, WANTED.frames * 2, 16, 6, CancelInSearch()
        )


def _distributed_faults(seed: int) -> tuple[bytes, list[ReadBlock]]:
    rng = random.Random(812900 + seed)
    words = [rng.randrange(65536) for _ in range(5880)]
    if seed % 5 == 1:
        words[:700] = [0] * 700
    elif seed % 5 == 2:
        words[800:1800] = [113, 428, 3021, 729] * 250
    expected = struct.pack("<5880H", *words)
    reads = []
    for index in range(16):
        values = words.copy()
        if index < 7:
            positions = range(900, 1900, 48)
        elif index < 11:
            positions = range(912, 1900, 24)
        elif index == 11:
            positions = range(912, 1900, 48)
        else:
            positions = (2200 + index * 7,)
        for position in positions:
            values[position] ^= 0x5B
        for _ in range(seed % 4):
            values[rng.randrange(100, 4700)] ^= rng.randrange(1, 65536)
        if seed % 6 == 1 and index % 4 == 0:
            del values[2300 + index % 8 * 30]
            values.append(0)
        elif seed % 6 == 2 and index % 4 == 1:
            position = 2300 + index % 8 * 30
            values.insert(position, values[position])
            values.pop()

        flags = None
        if seed % 7 == 0 and index % 3 == 0:
            marked = bytearray(2940)
            marked[450:460] = b"\x0f" * 10
            flags = bytes(marked)
        reads.append(
            ReadBlock(
                "distributed-template-damage",
                SectorAddress(0),
                struct.pack("<5880H", *values),
                index + 1,
                True,
                flags,
            )
        )
    return expected[: WANTED.frames * 4], reads


def test_raw_shared_runs_recover_dense_substitutions_after_a_silent_prefix() -> None:
    # Separate read groups have substitutions every 24 or 48 words, plus three
    # scattered changes per packet. A raw matching run bridges a partly mapped
    # interior and supplies the final whole-frame majority.
    expected, reads = _distributed_faults(171)
    originals = tuple(reads)

    result = reconstruction.reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert result.agreement.pcm == expected
    assert not result.agreement.unresolved
    assert tuple(reads) == originals


def test_focused_template_retains_earlier_confirmed_frames_and_conflicts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Repeated audio still requires a focused template after sparse matching.
    # Its extra six frames must preserve earlier PCM and conflict evidence.
    expected, reads = _distributed_faults(107)
    with monkeypatch.context() as previous:
        previous.setattr(reconstruction, "rank_focused_templates", lambda *args: ())
        first = reconstruction.reconstruct(reads, WANTED, None, 6, CancellationToken())
    result = reconstruction.reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert sum(span.frames for span in first.agreement.unresolved) == 1902
    assert sum(span.frames for span in result.agreement.unresolved) == 1896
    assert preserves_and_extends(first.agreement, result.agreement, CancellationToken())
    before = {
        part.start + index: part.pcm[index * 4 : (index + 1) * 4]
        for part in first.agreement.confirmed
        for index in range(part.frames)
    }
    after = {
        part.start + index: part.pcm[index * 4 : (index + 1) * 4]
        for part in result.agreement.confirmed
        for index in range(part.frames)
    }
    assert all(after.get(position) == value for position, value in before.items())
    prior_conflicts = {
        frame
        for span in first.agreement.conflicting_ranges
        for frame in range(span.start, span.end)
    }
    final_conflicts = {
        frame
        for span in result.agreement.conflicting_ranges
        for frame in range(span.start, span.end)
    }
    assert prior_conflicts
    assert prior_conflicts <= final_conflicts

    assert all(
        value == expected[position * 4 : (position + 1) * 4]
        for position, value in after.items()
    )


@pytest.mark.parametrize(("seed", "before", "after"), [(1, 0, 0), (107, 1902, 1896)])
def test_focused_template_adds_original_audio_only_when_still_needed(
    seed: int,
    before: int,
    after: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected, reads = _distributed_faults(seed)
    originals = tuple(reads)
    with monkeypatch.context() as previous:
        previous.setattr(reconstruction, "rank_focused_templates", lambda *args: ())
        first = reconstruction.reconstruct(reads, WANTED, None, 6, CancellationToken())
    result = reconstruction.reconstruct(reads, WANTED, None, 6, CancellationToken())

    assert sum(span.frames for span in first.agreement.unresolved) == before
    assert sum(span.frames for span in result.agreement.unresolved) == after
    if before > after:
        assert preserves_and_extends(
            first.agreement, result.agreement, CancellationToken()
        )
    else:
        assert first.agreement.confirmed == result.agreement.confirmed
    assert tuple(reads) == originals
    for part in result.agreement.confirmed:
        assert part.pcm == expected[part.start * 4 : (part.start + part.frames) * 4]


def test_tie_break_uses_only_remaining_ranges() -> None:
    # Candidate 1 agrees with the majority everywhere except the remaining
    # frame. Candidate 2 differs only in that frame and should be tried next.
    original = bytes(range(64))
    wrong = original[:16] + b"\xff" * 4 + original[20:]
    reads = tuple(
        WordRead(index + 1, 0, 0, original if index else wrong, bytes(32))
        for index in range(16)
    )
    missing = (SampleRange(SampleFramePosition(4), SampleFramePosition(5)),)

    selected = rank_focused_templates(
        reads[:2], reads, 0, missing, 16, 6, CancellationToken()
    )

    assert selected == (reads[1], reads[0])


def test_remaining_originals_are_ranked_again_only_when_missing_ranges_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, blocks = _damaged_reads()
    calls = []

    def incomplete(
        blocks: list[ReadBlock],
        wanted: SampleRange,
        aligned: StartAlignedReads,
        required: int,
        cancel: CancellationToken,
        *,
        confirm_positioned: bool,
        prepare_candidate: bool = False,
    ) -> reconstruction._Attempt:
        calls.append(aligned.reads[0].acquisition_id)
        first_missing = 1 if len(calls) < 5 else 7
        result = _agreement(((first_missing, 20),))
        return reconstruction._Attempt(reconstruction.Reconstruction(True, result))

    def tied(
        reads: tuple[WordRead, ...],
        *args: object,
    ) -> tuple[WordRead, ...]:
        return reads[1:]

    monkeypatch.setattr(reconstruction, "_reconstruct_aligned", incomplete)
    monkeypatch.setattr(reconstruction, "rank_alternate_templates", tied)
    rank = Mock(wraps=rank_focused_templates)
    monkeypatch.setattr(reconstruction, "rank_focused_templates", rank)
    reconstruction.reconstruct(blocks, WANTED, None, 6, CancellationToken())

    assert len(calls) == len(blocks)
    assert len(set(calls)) == len(blocks)
    assert [call.args[3] for call in rank.call_args_list] == [
        _agreement(((1, 20),)).unresolved,
        _agreement(((7, 20),)).unresolved,
    ]


def test_rerank_after_trying_a_template_that_shares_an_acquisition_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, blocks = _damaged_reads()
    original = WordRead(1, 0, 0, blocks[0].pcm, bytes(len(blocks[0].pcm) // 2))
    shared = replace(original, acquisition_id=2)
    partial = replace(shared, flags=bytes([1]) * 16 + shared.flags[16:])
    separate = replace(original, acquisition_id=3)
    candidates = (original, shared, partial, separate)
    missing = _agreement(((0, 20),))
    baseline = reconstruction._Attempt(reconstruction.Reconstruction(True, missing))

    monkeypatch.setattr(
        reconstruction, "_reconstruct_aligned", lambda *a, **kw: baseline
    )
    monkeypatch.setattr(
        reconstruction, "rank_alternate_templates", lambda *a: candidates
    )
    attempt = Mock(return_value=baseline)
    monkeypatch.setattr(reconstruction, "_try_template", attempt)
    reconstruction.reconstruct(blocks, WANTED, None, 6, CancellationToken())

    # Both shared templates contribute to their ID's score until one is tried.
    # After that the clean separate template outranks the partly flagged sibling.
    assert [call.args[0] for call in attempt.call_args_list] == [
        original,
        shared,
        separate,
        partial,
    ]


def test_focus_distinguishes_clean_and_flagged_copies_of_the_same_values() -> None:
    pcm = bytes(range(64))
    flagged = WordRead(1, 0, 0, pcm, b"\x01" * 32)
    reads = (flagged, *(WordRead(i, 0, 0, pcm, bytes(32)) for i in range(2, 17)))
    missing = (SampleRange(SampleFramePosition(4), SampleFramePosition(5)),)

    selected = rank_focused_templates(
        reads[:2], reads, 0, missing, 16, 6, CancellationToken()
    )

    assert selected == (reads[1], reads[0])


def test_focus_can_schedule_a_clean_minority_when_other_reads_are_flagged() -> None:
    pcm = bytes(range(64))
    other = pcm[:16] + b"\xff" * 4 + pcm[20:]
    reads = tuple(
        WordRead(
            acquisition_id=index + 1,
            read_start=0,
            word_offset=0,
            pcm=pcm if 1 <= index <= 6 else other,
            flags=b"\x01" * 32 if index >= 7 else bytes(32),
        )
        for index in range(16)
    )
    missing = (SampleRange(SampleFramePosition(4), SampleFramePosition(5)),)

    selected = rank_focused_templates(
        reads[:2], reads, 0, missing, 16, 6, CancellationToken()
    )

    assert selected == (reads[1], reads[0])


def test_later_originals_recover_coordinates_after_two_alternatives_stall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rng = random.Random(42000)
    frames = 1176
    expected = rng.randbytes(frames * 4)
    blocks = []
    for index in range(16):
        pcm = bytearray(expected)
        masks = bytearray(frames)
        for frame in rng.sample(range(40, frames - 40), 100):
            for byte in range(frame * 4, frame * 4 + 4):
                pcm[byte] ^= 0x55
            masks[frame - 1 : frame + 2] = bytes([15]) * 3
        blocks.append(
            ReadBlock(
                "distributed-damage",
                SectorAddress(0),
                bytes(pcm),
                index + 1,
                True,
                bytes(masks),
            )
        )
    originals = tuple(blocks)
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(588))
    rank = reconstruction.rank_alternate_templates
    with monkeypatch.context() as limited:
        limited.setattr(
            reconstruction, "rank_alternate_templates", lambda *args: rank(*args)[:2]
        )
        before = reconstruction.reconstruct(
            blocks, wanted, None, 6, CancellationToken()
        )

    after = reconstruction.reconstruct(blocks, wanted, None, 6, CancellationToken())

    assert preserves_and_extends(before.agreement, after.agreement, CancellationToken())
    assert all(
        part.pcm == expected[part.start * 4 : (part.start + part.frames) * 4]
        for part in after.agreement.confirmed
    )
    assert tuple(blocks) == originals
