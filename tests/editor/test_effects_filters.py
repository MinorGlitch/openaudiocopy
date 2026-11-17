import math
import random

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.editor.effects import (
    Equalizer,
    NoiseProfile,
    NoiseReduction,
    profile_noise,
)

from .effect_helpers import MemoryAudio, apply, frames, region


def test_flat_equalizer_is_exact_at_file_and_selection_boundaries() -> None:
    randomizer = random.Random(9381)
    source = MemoryAudio(
        [
            (randomizer.randint(-32768, 32767), randomizer.randint(-32768, 32767))
            for _ in range(5003)
        ]
    )
    for first, end in ((0, 1), (0, 5003), (997, 4101), (5002, 5003)):
        assert (
            apply(source, Equalizer(), first, end, chunk=257)
            == source.pcm[first * 4 : end * 4]
        )
    assert max(count for _, count in source.reads) <= 4096


def test_master_gain_and_selected_channels_have_independent_expectations() -> None:
    source = MemoryAudio(
        [(int(8000 * math.sin(2 * math.pi * n / 37)), 1234) for n in range(10000)]
    )
    gain = 10 ** (-6 / 20)
    result = frames(apply(source, Equalizer(master_db=-6, channels=1), 313, 9021))
    for (original, _), (left, right) in zip(
        frames(source.pcm)[313:9021], result, strict=True
    ):
        assert abs(left - original * gain) <= 0.500001
        assert right == 1234
    assert apply(
        source, Equalizer(master_db=-6, channels=1), 313, 9021, chunk=7
    ) == apply(source, Equalizer(master_db=-6, channels=1), 313, 9021, chunk=4096)


def test_high_frequency_equalizer_applies_the_conjugate_pair() -> None:
    source = MemoryAudio(
        [
            (round(3000 * math.sin(2 * math.pi * 2047 * n / 4096)), 0)
            for n in range(14000)
        ]
    )
    effect = Equalizer(bands_db=(0, 0, 0, 0, 0, 0, 0, 6))
    result = frames(apply(source, effect, 4096, 10000))
    gain = 10 ** (6 / 20)
    for (left, right), (original, _) in zip(
        result, frames(source.pcm)[4096:10000], strict=True
    ):
        assert abs(left - original * gain) < 3
        assert right == 0


def test_profile_does_not_include_audio_outside_the_selection() -> None:
    source = MemoryAudio(
        [(30000, -30000)] * 32 + [(0, 0)] * 4096 + [(30000, -30000)] * 32
    )
    profile = profile_noise(source, region(32, 4128), CancellationToken())
    assert profile.left == profile.right == (0.0,) * 2049
    assert source.reads == [(32, 4096)]
    with pytest.raises(ValueError, match="4096"):
        profile_noise(source, region(32, 1000), CancellationToken())


def test_profile_channels_and_noise_floor_are_independent() -> None:
    source = MemoryAudio(
        [(round(40 * math.sin(2 * math.pi * n / 64)), 0) for n in range(12288)]
    )
    profile = profile_noise(source, region(0, 4096), CancellationToken())
    assert max(profile.left) > 0
    assert max(profile.right) == 0
    assert (
        apply(
            source,
            NoiseReduction(profile, attenuation_db=0, threshold_dbfs=0),
            2048,
            10240,
        )
        == source.pcm[2048 * 4 : 10240 * 4]
    )
    reduced = frames(
        apply(
            source,
            NoiseReduction(profile, attenuation_db=12, threshold_dbfs=0),
            2048,
            10240,
        )
    )
    assert max(abs(left) for left, _ in reduced) <= 11
    assert all(right == 0 for _, right in reduced)
    assert (
        apply(source, NoiseReduction(profile, channels=2), 0, 123)
        == source.pcm[: 123 * 4]
    )


def test_loud_audio_bypasses_reduction_without_changing_zero_bins() -> None:
    source = MemoryAudio([(10000, -10000)] * 5000)
    huge = NoiseProfile(left=(4096.0,) * 2049, right=(4096.0,) * 2049)
    result = frames(
        apply(source, NoiseReduction(huge, threshold_dbfs=-120), 2048, 2952)
    )
    assert max(abs(left - 10000) for left, _ in result) <= 1
    silent = MemoryAudio([(0, 0)] * 5000)
    assert apply(silent, NoiseReduction(huge)) == silent.pcm


def test_profile_validation_and_cancelled_analysis() -> None:
    with pytest.raises(ValueError, match="magnitude"):
        NoiseProfile(left=(math.nan,) * 2049, right=(0.0,) * 2049)
    with pytest.raises(ValueError, match="incompatible"):
        NoiseProfile(left=(0.0,) * 2049, right=(0.0,) * 2049, sample_rate=48000)
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        profile_noise(MemoryAudio([(0, 0)] * 4096), region(0, 4096), cancel)
