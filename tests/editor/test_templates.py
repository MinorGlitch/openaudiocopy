import random

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.editor.templates import render_replacement, search_template

from .effect_helpers import MemoryAudio, frames, region


@pytest.mark.parametrize("chunk", [1, 13, 1024, 65536])
@pytest.mark.parametrize("channels", [1, 2, 3])
def test_search_matches_independent_exhaustive_scores(
    chunk: int, channels: int
) -> None:
    randomizer = random.Random(149)
    samples = [
        (randomizer.randint(-32768, 32767), randomizer.randint(-32768, 32767))
        for _ in range(319)
    ]
    pattern = [
        (randomizer.randint(-32768, 32767), randomizer.randint(-32768, 32767))
        for _ in range(41)
    ]
    source, template = MemoryAudio(samples), MemoryAudio(pattern)
    scores = [
        sum(
            (samples[first + i][channel] - pattern[i][channel]) ** 2
            for i in range(41)
            for channel in (0, 1)
            if channels & (1 << channel)
        )
        for first in range(7, 260)
    ]
    match = search_template(
        source,
        template,
        region(12, 295),
        CancellationToken(),
        channels=channels,
        margin=5,
        chunk_frames=chunk,
    )
    assert match is not None
    assert match.region == region(
        7 + scores.index(min(scores)), 7 + scores.index(min(scores)) + 41
    )
    assert match.score == min(scores)
    assert match.tied_positions == scores.count(min(scores))
    assert match.compared_frames == 41
    assert match.channels == channels
    assert max(count for _, count in source.reads) <= 65536


def test_search_cursor_margin_and_last_valid_placement() -> None:
    pattern = [(1000, -2000), (3000, -4000), (5000, -6000)]
    source = MemoryAudio([(0, 0)] * 1100 + pattern)
    match = search_template(
        source, MemoryAudio(pattern), region(1000, 1000), CancellationToken()
    )
    assert match is not None and match.region == region(1100, 1103)
    assert match.score == 0 and not match.ambiguous
    # Exact-sized selection and zero margin still examine its valid placement.
    match = search_template(
        source, MemoryAudio(pattern), region(1100, 1103), CancellationToken(), margin=0
    )
    assert match is not None and match.region.start == 1100


def test_search_reports_ties_and_channel_specific_matches() -> None:
    source = MemoryAudio([(100, 900), (200, 1000), (100, 300), (200, 400)])
    template = MemoryAudio([(100, 300), (200, 400)])
    left = search_template(
        source,
        template,
        region(0, 4),
        CancellationToken(),
        channels=1,
        margin=0,
        chunk_frames=1,
    )
    both = search_template(
        source, template, region(0, 4), CancellationToken(), margin=0, chunk_frames=1
    )
    assert left is not None and left.region == region(0, 2)
    assert left.score == 0 and left.tied_positions == 2 and left.ambiguous
    assert both is not None and both.region == region(2, 4)
    assert both.score == 0 and both.tied_positions == 1


def test_long_template_scores_its_prefix_but_replaces_full_length() -> None:
    template = MemoryAudio([(7, -7)] * 4096 + [(1234, -1234)] * 100)
    source = MemoryAudio([(0, 0)] * 7 + [(7, -7)] * 4096 + [(9, -9)] * 100)
    match = search_template(
        source, template, region(7, source.frames), CancellationToken(), margin=0
    )
    assert match is not None
    assert match.score == 0 and match.compared_frames == 4096
    assert match.region == region(7, 4203)
    replacement = b"".join(
        render_replacement(
            source, match.region, template, CancellationToken(), chunk_frames=7
        )
    )
    assert replacement == template.pcm
    assert source.pcm.endswith(MemoryAudio([(9, -9)] * 100).pcm)


def test_silent_and_nonmatching_audio_do_not_claim_unique_or_exact_match() -> None:
    source = MemoryAudio([(0, 0)] * 10)
    match = search_template(
        source, MemoryAudio([(0, 0)] * 3), region(0, 10), CancellationToken(), margin=0
    )
    assert match is not None and match.ambiguous and match.tied_positions == 8
    match = search_template(
        source,
        MemoryAudio([(32767, -32768)] * 3),
        region(0, 10),
        CancellationToken(),
        margin=0,
    )
    assert match is not None and match.ambiguous
    assert match.score == 3 * (32767**2 + 32768**2)
    assert match.score > 2**32


def test_search_cancellation_and_empty_candidate_window() -> None:
    source = MemoryAudio([(1, 2)] * 100)
    template = MemoryAudio([(3, 4)] * 10)
    assert search_template(template, source, region(0, 10), CancellationToken()) is None
    assert not template.reads and not source.reads
    cancel = CancellationToken()
    updates = []

    def update(done: int, total: int) -> None:
        updates.append((done, total))
        cancel.cancel()

    with pytest.raises(JobCancelled):
        search_template(
            source, template, region(0, 100), cancel, chunk_frames=7, progress=update
        )
    assert updates == [(7, 91)]
    assert len(source.reads) == 1


@pytest.mark.parametrize("chunk", [1, 3, 65536])
@pytest.mark.parametrize("channels", [1, 2, 3])
def test_replacement_preserves_unselected_channel_and_exact_length(
    chunk: int, channels: int
) -> None:
    source = MemoryAudio([(100 + i, -100 - i) for i in range(11)])
    incoming = MemoryAudio([(300 + i, -300 - i) for i in range(17)])
    output = b"".join(
        render_replacement(
            source,
            region(3, 8),
            incoming,
            CancellationToken(),
            source_start=9,
            channels=channels,
            chunk_frames=chunk,
        )
    )
    assert frames(output) == [
        (309 + i if channels & 1 else 103 + i, -309 - i if channels & 2 else -103 - i)
        for i in range(5)
    ]
    assert len(output) == 20
    assert all(9 <= first < first + count <= 14 for first, count in incoming.reads)


def test_search_and_replacement_reject_short_reads() -> None:
    class ShortAudio(MemoryAudio):
        def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
            return super().read(start, count, cancel)[:-4]

    source = ShortAudio([(1, 2)] * 100)
    template = MemoryAudio([(3, 4)] * 10)
    with pytest.raises(ValueError, match="incomplete"):
        search_template(source, template, region(0, 100), CancellationToken())
    with pytest.raises(ValueError, match="incomplete"):
        list(render_replacement(template, region(0, 10), source, CancellationToken()))


def test_replacement_checks_cancellation_before_reading_another_chunk() -> None:
    source = MemoryAudio([(1, 2)] * 20)
    template = MemoryAudio([(3, 4)] * 20)
    cancel = CancellationToken()
    output = render_replacement(source, region(0, 20), template, cancel, chunk_frames=3)
    assert len(next(output)) == 12
    cancel.cancel()
    with pytest.raises(JobCancelled):
        next(output)
    assert template.reads == [(0, 3)]
