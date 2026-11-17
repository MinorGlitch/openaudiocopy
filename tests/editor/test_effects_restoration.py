import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.editor.effects import GlitchRepair, Interpolate, find_pops

from .effect_helpers import MemoryAudio, apply, frames, region


@pytest.mark.parametrize("chunk", [1, 7, 16384])
def test_interpolation_bridges_external_samples_and_preserves_other_channel(
    chunk: int,
) -> None:
    source = MemoryAudio(
        [(77, 8), (-10, 10), (30000, 11), (-30000, 12), (1, 13), (6, 14), (99, 9)]
    )
    assert frames(apply(source, Interpolate(channels=1), 2, 5, chunk)) == [
        (-6, 11),
        (-2, 12),
        (2, 13),
    ]
    assert frames(source.pcm)[2:5] == [(30000, 11), (-30000, 12), (1, 13)]


def test_interpolation_refuses_missing_endpoints() -> None:
    source = MemoryAudio([(1, 2)] * 10)
    with pytest.raises(ValueError, match="each side"):
        apply(source, Interpolate(), 0, 4)
    with pytest.raises(ValueError, match="each side"):
        apply(source, Interpolate(), 3, 10)


@pytest.mark.parametrize("chunk", [1, 7, 257, 16384])
def test_glitch_repair_recovers_a_click_on_an_independent_ramp(chunk: int) -> None:
    clean = [(100 + n, -200 - n) for n in range(1200)]
    damaged = list(clean)
    damaged[587] = (32767, damaged[587][1])
    source = MemoryAudio(damaged)
    assert frames(apply(source, GlitchRepair(), chunk=chunk)) == clean
    assert frames(apply(source, GlitchRepair(channels=2), chunk=chunk)) == damaged


def test_glitch_detection_respects_threshold_and_unfinished_tail() -> None:
    low = [(0, 0)] * 100
    low[50] = (1000, -1000)
    source = MemoryAudio(low)
    assert apply(source, GlitchRepair(sensitivity=1024)) == source.pcm
    assert frames(apply(source, GlitchRepair(sensitivity=10))) == [(0, 0)] * 100
    tail = [(0, 0)] * 100
    tail[-3] = (32767, -32768)
    source = MemoryAudio(tail)
    assert apply(source, GlitchRepair()) == source.pcm


def test_pops_return_bounded_channel_specific_candidates_without_edits() -> None:
    original = [(0, 0)] * 4000
    original[900] = (32767, 0)
    original[1600] = (0, -32768)
    source = MemoryAudio(original)
    pops = find_pops(source, region(0, 4000), CancellationToken())
    assert any(
        pop.channel == 0 and pop.region.start <= 900 < pop.region.end for pop in pops
    )
    assert any(
        pop.channel == 1 and pop.region.start <= 1600 < pop.region.end for pop in pops
    )
    assert all(0 <= pop.region.start < pop.region.end <= 4000 for pop in pops)
    assert frames(source.pcm) == original
    assert (
        find_pops(MemoryAudio([(0, 0)] * 4000), region(0, 4000), CancellationToken())
        == ()
    )


def test_pop_analysis_checks_cancellation_and_result_limit() -> None:
    source = MemoryAudio([(0, 0)] * 100)
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        find_pops(source, region(0, 100), cancel)
    with pytest.raises(ValueError, match="limit"):
        find_pops(source, region(0, 100), CancellationToken(), maximum_results=0)


def test_glitch_classifier_uses_a_strict_threshold() -> None:
    for center, expected in ((10, 10), (11, 0), (-10, -10), (-11, 0)):
        original = [(0, 0)] * 40
        original[20] = (center, 7)
        output = frames(
            apply(MemoryAudio(original), GlitchRepair(sensitivity=10, channels=1))
        )
        assert output[20] == (expected, 7)
        assert all(
            right == frame[1]
            for (_, right), frame in zip(output, original, strict=True)
        )
