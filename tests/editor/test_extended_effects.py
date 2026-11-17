import math
import random
from collections.abc import Iterator
from dataclasses import replace

import numpy as np
import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.editor.delays import Echo, Flanger, Phaser, Reverb, render_delay
from openaudiocopy.core.editor.smoothing import Smooth, render_smoothing
from openaudiocopy.core.editor.waveform_replacement import (
    ReplaceFrequencies,
    _continuation,
    render_replacement,
)

from .effect_helpers import MemoryAudio, frames, region


def trunc(numerator: int, denominator: int) -> int:
    value = abs(numerator) // denominator
    return -value if numerator < 0 else value


def clipped(value: int) -> int:
    return max(-32768, min(32767, value))


def delay_expected(
    original: list[tuple[int, int]],
    start: int,
    end: int,
    effect: Echo | Phaser | Flanger | Reverb,
) -> list[tuple[int, int]]:
    def at(position: int, channel: int) -> int:
        return original[position][channel] if 0 <= position < len(original) else 0

    result = []
    for frame in range(start, end):
        stereo = list(original[frame])
        for channel in (0, 1):
            if not effect.channels & (1 << channel):
                continue
            dry = original[frame][channel]
            if isinstance(effect, Reverb):
                numerator = 100 * dry
                for delay, volume in zip(
                    effect.delays_frames, effect.gains_percent, strict=True
                ):
                    numerator += volume * at(frame - delay, channel)
                denominator = 100 + trunc(4 * sum(effect.gains_percent), 10)
            else:
                position = frame - effect.delay_frames
                if isinstance(effect, Flanger):
                    phase = (
                        ((frame - start) % effect.period_frames)
                        * math.tau
                        / effect.period_frames
                    )
                    position += int((math.sin(phase) + 1) * effect.delay_frames / 2)
                wet = effect.gain_percent * at(position, channel)
                if isinstance(effect, Echo):
                    numerator = 100 * dry + wet
                elif isinstance(effect, Phaser):
                    numerator = 100 * dry - wet
                else:
                    numerator = 100 * dry - trunc(wet, 100)
                denominator = 100 + trunc(5 * effect.gain_percent, 10)
            stereo[channel] = clipped(trunc(numerator, denominator))
        result.append((stereo[0], stereo[1]))
    return result


@pytest.mark.parametrize("chunk", [1, 17, 2352, 65536])
@pytest.mark.parametrize("channels", [1, 2, 3])
@pytest.mark.parametrize(
    "effect",
    [
        Echo(delay_frames=7, gain_percent=73),
        Phaser(delay_frames=11, gain_percent=65),
        Flanger(delay_frames=26, period_frames=103, gain_percent=57),
        Reverb(
            delays_frames=(0, 1, 2, 4, 8, 19), gains_percent=(99, 13, 75, 82, 3, 41)
        ),
    ],
)
def test_delay_scalar_equations_channels_and_chunks(
    chunk: int, channels: int, effect: Echo | Phaser | Flanger | Reverb
) -> None:
    rng = random.Random(49102)
    original = [
        (rng.randrange(-32768, 32768), rng.randrange(-32768, 32768))
        for _ in range(1200)
    ]
    source = MemoryAudio(original)
    effect = replace(effect, channels=channels)
    output = list(
        render_delay(source, region(3, 1199), effect, CancellationToken(), chunk)
    )
    assert all(0 < len(block) <= chunk * 4 for block in output)
    assert frames(b"".join(output)) == delay_expected(original, 3, 1199, effect)
    assert frames(source.pcm) == original


@pytest.mark.parametrize("effect", [Echo(), Phaser(), Flanger(), Reverb()])
def test_delay_zero_volume_is_exact_and_no_history_reads(
    effect: Echo | Phaser | Flanger | Reverb,
) -> None:
    original = [(i - 100, 500 - i) for i in range(1000)]
    source = MemoryAudio(original)
    if isinstance(effect, Reverb):
        effect = replace(effect, gains_percent=(0,) * 6)
    else:
        effect = replace(effect, gain_percent=0)
    output = b"".join(
        render_delay(source, region(20, 500), effect, CancellationToken(), 33)
    )
    assert frames(output) == original[20:500]
    assert source.reads == [(20, 480)]


def test_flanger_stereo_phase_and_maximum_history_are_bounded() -> None:
    original = [(((i * 883) % 64000) - 32000,) * 2 for i in range(18000)]
    effect = Flanger(delay_frames=88200, period_frames=101, gain_percent=100)
    source = MemoryAudio(original)
    output = frames(
        b"".join(
            render_delay(source, region(0, 18000), effect, CancellationToken(), 127)
        )
    )
    assert output == delay_expected(original, 0, 18000, effect)
    assert all(left == right for left, right in output)
    left_only = frames(
        b"".join(
            render_delay(
                source,
                region(0, 18000),
                replace(effect, channels=1),
                CancellationToken(),
                65536,
            )
        )
    )
    assert [left for left, _ in output] == [left for left, _ in left_only]
    assert [right for _, right in left_only] == [right for _, right in original]
    assert all(
        0 <= start < start + count <= source.frames and count <= 65536
        for start, count in source.reads
    )


@pytest.mark.parametrize("channels", [1, 2, 3])
@pytest.mark.parametrize("chunk", [1, 3, 16385])
def test_smoothing_uses_original_neighbors_and_preserves_edges(
    channels: int, chunk: int
) -> None:
    original = [(10, -10), (0, 0), (10000, -10000), (0, 0), (0, 0), (0, 0)]
    expected = []
    weights = (1, 2, 4, 2, 1)
    for index, pair in enumerate(original):
        value = list(pair)
        for channel in (0, 1):
            if channels & (1 << channel):
                total = sum(
                    weight
                    * original[max(0, min(len(original) - 1, index + offset - 2))][
                        channel
                    ]
                    for offset, weight in enumerate(weights)
                )
                value[channel] = trunc(total, 10)
        expected.append(tuple(value))
    source = MemoryAudio(original)
    output = frames(
        b"".join(
            render_smoothing(
                source,
                region(0, len(original)),
                Smooth(channels),
                CancellationToken(),
                chunk,
            )
        )
    )
    assert output == expected
    assert frames(source.pcm) == original


def test_smoothing_selection_context_and_single_frame_constant() -> None:
    source = MemoryAudio([(0, 10), (0, 20), (10000, 30), (0, 40), (0, 50)])
    output = frames(
        b"".join(
            render_smoothing(source, region(2, 3), Smooth(1), CancellationToken(), 1)
        )
    )
    assert output == [(4000, 30)]
    constant = MemoryAudio([(-32768, 32767)])
    assert (
        b"".join(
            render_smoothing(constant, region(0, 1), Smooth(), CancellationToken(), 100)
        )
        == constant.pcm
    )


def periodic_audio(count: int) -> list[tuple[int, int]]:
    pattern = [((i * 1027) % 22000 - 11000) for i in range(37)]
    return [(pattern[i % 37], pattern[(i + 3) % 37] // 2 + 700) for i in range(count)]


@pytest.mark.parametrize("chunk", [1, 7, 65536])
@pytest.mark.parametrize("channels", [1, 2, 3])
def test_waveform_replacement_recovers_periodic_passage_and_preserves_other_channel(
    chunk: int, channels: int
) -> None:
    original = periodic_audio(6000)
    damaged = original.copy()
    damaged[2800:2837] = [(32767, -32768)] * 37
    source = MemoryAudio(damaged)
    blocks = list(
        render_replacement(
            source,
            region(2800, 2837),
            ReplaceFrequencies(channels),
            CancellationToken(),
            chunk,
        )
    )
    expected = [
        (left if channels & 1 else 32767, right if channels & 2 else -32768)
        for left, right in original[2800:2837]
    ]
    assert frames(b"".join(blocks)) == expected
    assert all(0 < len(block) <= chunk * 4 for block in blocks)
    assert frames(source.pcm) == damaged


def test_waveform_replacement_constant_channels_are_independent() -> None:
    original = [(400, -700)] * 1200
    original[550:560] = [(20000, 20000)] * 10
    source = MemoryAudio(original)
    output = frames(
        b"".join(
            render_replacement(
                source, region(550, 560), ReplaceFrequencies(), CancellationToken(), 2
            )
        )
    )
    assert output == [(400, -700)] * 10


def test_waveform_fit_is_applied_to_the_continuation() -> None:
    candidate = np.array([1000, -1000] * 128, dtype=np.float64)
    doubled = np.concatenate((candidate, candidate * 2))
    result = _continuation(doubled, 256, 16, CancellationToken())
    assert result.tolist() == (candidate[:16] * 4).tolist()

    shifted = np.concatenate((candidate, candidate + 25))
    result = _continuation(shifted, 256, 16, CancellationToken())
    assert result.tolist() == (candidate[:16] + 50).tolist()


def test_waveform_replacement_refuses_an_unstable_gain() -> None:
    candidate = [(100, -100), (-100, 100)] * 128
    reference = [(left * 10, right * 10) for left, right in candidate]
    source = MemoryAudio(candidate + reference + [(0, 0)] * 10 + [(0, 0)] * 512)
    with pytest.raises(ValueError, match="stable nearby waveform"):
        list(
            render_replacement(
                source, region(512, 522), ReplaceFrequencies(), CancellationToken(), 128
            )
        )


def test_waveform_search_checks_cancellation_between_candidate_batches() -> None:
    class SearchCancellation(CancellationToken):
        checks = 0

        def check(self) -> None:
            self.checks += 1
            if self.checks == 3:
                self.cancel()
            super().check()

    random_audio = (
        np.random.default_rng(718).integers(-1000, 1000, 32768).astype(np.float64)
    )
    cancel = SearchCancellation()
    with pytest.raises(JobCancelled):
        _continuation(random_audio, 256, 20, cancel)
    assert cancel.checks == 3


def test_replacement_rejects_context_and_length_before_reading() -> None:
    source = MemoryAudio([(0, 0)] * 20000)
    for selected in (region(1, 10), region(19990, 19999), region(5000, 7033)):
        with pytest.raises(ValueError):
            list(
                render_replacement(
                    source, selected, ReplaceFrequencies(), CancellationToken(), 10
                )
            )
        assert not source.reads


@pytest.mark.parametrize("operation", ["delay", "smooth", "replace"])
def test_effect_cancellation_and_short_reads(operation: str) -> None:
    class ShortAudio(MemoryAudio):
        def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
            return super().read(start, count, cancel)[:-1]

    def render(source: MemoryAudio, token: CancellationToken) -> Iterator[bytes]:
        selected = region(1000, 1010)
        if operation == "delay":
            return render_delay(source, selected, Echo(), token, 2)
        if operation == "smooth":
            return render_smoothing(source, selected, Smooth(), token, 2)
        return render_replacement(source, selected, ReplaceFrequencies(), token, 2)

    source = MemoryAudio(periodic_audio(3000))
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        list(render(source, cancel))
    assert not source.reads
    token = CancellationToken()
    stream = render(source, token)
    assert len(next(stream)) == 8
    token.cancel()
    with pytest.raises(JobCancelled):
        next(stream)
    with pytest.raises(ValueError, match="incomplete"):
        list(render(ShortAudio(periodic_audio(3000)), CancellationToken()))


@pytest.mark.parametrize(
    "settings",
    [
        {"delay_frames": -1},
        {"delay_frames": 88201},
        {"delay_frames": 1.5},
        {"gain_percent": -1},
        {"gain_percent": 101},
        {"channels": 0},
    ],
)
def test_delay_settings_reject_invalid_values(settings: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        Echo(**settings)


def test_effect_specific_parameter_limits() -> None:
    with pytest.raises(ValueError):
        Phaser(delay_frames=2206)
    with pytest.raises(ValueError):
        Flanger(period_frames=0)
    with pytest.raises(ValueError):
        Reverb(delays_frames=(1,) * 5)
    with pytest.raises(ValueError):
        Reverb(delays_frames=(8821,) * 6)
    with pytest.raises(ValueError):
        Reverb(gains_percent=(101,) * 6)
