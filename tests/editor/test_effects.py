import math
import struct

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.editor.effects import (
    DC,
    ChannelMode,
    Channels,
    Equalizer,
    Fade,
    Gain,
    Normalize,
    Reverse,
    render_effect,
)

from .effect_helpers import MemoryAudio, apply, frames, region


@pytest.mark.parametrize("chunk", [1, 3, 64])
def test_unity_and_selected_channel_saturation(chunk: int) -> None:
    original = [(-32768, 32767), (-15000, 12000), (-1, 1), (0, 0), (9000, -6000)]
    source = MemoryAudio(original)
    assert apply(source, Gain(), chunk=chunk) == source.pcm
    assert frames(
        apply(source, Gain(db=20 * math.log10(2), channels=1), 1, 4, chunk)
    ) == [(-30000, 12000), (-2, 1), (0, 0)]
    assert frames(apply(source, Gain(db=20 * math.log10(2)), chunk=chunk))[0] == (
        -32768,
        32767,
    )
    assert frames(source.pcm) == original


@pytest.mark.parametrize("chunk", [1, 2, 5, 65536])
def test_reverse_preserves_odd_midpoint_and_channel_positions(chunk: int) -> None:
    original = [(index, 100 + index) for index in range(9)]
    source = MemoryAudio(original)
    assert frames(apply(source, Reverse(), 2, 7, chunk)) == original[2:7][::-1]
    assert frames(apply(source, Reverse(channels=1), 2, 7, chunk)) == [
        (6 - index, 102 + index) for index in range(5)
    ]


def test_dc_mean_uses_selection_and_independent_channels() -> None:
    source = MemoryAudio(
        [(30000, -30000), (-8, 10), (-6, 10), (-4, 10), (30000, -30000)]
    )
    expected = [(-2, 0), (0, 0), (2, 0)]
    for chunk in (1, 2, 32):
        assert frames(apply(source, DC(), 1, 4, chunk)) == expected
        assert frames(apply(source, DC(channels=2), 1, 4, chunk)) == [
            (-8, 0),
            (-6, 0),
            (-4, 0),
        ]
    assert frames(apply(MemoryAudio([(-32768, 32767)]), DC())) == [(0, 0)]
    assert (
        frames(apply(source, DC(left=65535, right=-65535), 1, 4))
        == [(32767, -32768)] * 3
    )


def test_normalization_uses_final_right_peak_and_preserves_balance() -> None:
    source = MemoryAudio([(500, -250), (0, -1000)])
    assert frames(apply(source, Normalize(), chunk=1)) == [(16384, -8192), (0, -32767)]
    assert frames(apply(MemoryAudio([(1, -32768)]), Normalize())) == [(1, -32767)]
    silent = MemoryAudio([(0, 0)] * 7)
    assert apply(silent, Normalize()) == silent.pcm


@pytest.mark.parametrize("logarithmic", [False, True])
def test_fades_have_explicit_silent_and_unity_endpoints(logarithmic: bool) -> None:
    source = MemoryAudio([(10000, -10000)] * 7)
    effect = Fade(start_gain=0, end_gain=1, logarithmic=logarithmic, channels=1)
    output = frames(apply(source, effect, 1, 6, chunk=2))
    assert output[0] == (0, -10000)
    assert output[-1] == (10000, -10000)
    assert [frame[0] for frame in output] == sorted(frame[0] for frame in output)
    assert apply(source, effect, 1, 6, chunk=1) == apply(source, effect, 1, 6, chunk=64)
    assert frames(apply(source, Fade(1, 0, logarithmic), 1, 6))[-1] == (0, 0)
    assert frames(apply(source, Fade(), 2, 3)) == [(0, 0)]


def test_channel_operations_use_original_pair() -> None:
    source = MemoryAudio([(100, -51), (-32768, 32767)])
    assert frames(apply(source, Channels(ChannelMode.MONO))) == [(24, 24), (0, 0)]
    assert frames(apply(source, Channels(ChannelMode.SWAP))) == [
        (-51, 100),
        (32767, -32768),
    ]
    assert frames(apply(source, Channels(ChannelMode.LEFT_TO_RIGHT))) == [
        (100, 100),
        (-32768, -32768),
    ]
    assert frames(apply(source, Channels(ChannelMode.RIGHT_TO_LEFT))) == [
        (-51, -51),
        (32767, 32767),
    ]
    assert frames(apply(source, Channels(ChannelMode.INVERT, channels=1))) == [
        (-100, -51),
        (32767, 32767),
    ]


def test_cancellation_between_chunks_and_during_first_pass() -> None:
    source = MemoryAudio([(20, 30)] * 100)
    cancel = CancellationToken()
    stream = render_effect(source, region(0, 100), Gain(db=3), cancel, chunk_frames=4)
    assert len(next(stream)) == 16
    cancel.cancel()
    with pytest.raises(JobCancelled):
        next(stream)
    with pytest.raises(JobCancelled):
        list(render_effect(source, region(0, 100), Normalize(), cancel))
    assert source.pcm == MemoryAudio([(20, 30)] * 100).pcm


def test_short_reads_are_never_silently_padded() -> None:
    class ShortAudio(MemoryAudio):
        def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
            return super().read(start, count, cancel)[:-4]

    source = ShortAudio([(20, 30)] * 10)
    for effect in (Gain(), Equalizer(), DC(), Reverse()):
        with pytest.raises(ValueError, match="incomplete"):
            apply(source, effect)


@pytest.mark.parametrize("first,end", [(-1, 2), (2, 2), (0, 6)])
def test_invalid_selections_are_rejected(first: int, end: int) -> None:
    with pytest.raises(ValueError, match="selection"):
        apply(MemoryAudio([(0, 0)] * 5), Gain(), first, end)


def test_effect_parameters_reject_nonfinite_and_invalid_masks() -> None:
    with pytest.raises(ValueError):
        Gain(db=math.nan)
    with pytest.raises(ValueError):
        Normalize(target_dbfs=1)
    with pytest.raises(ValueError):
        Gain(channels=0)
    with pytest.raises(ValueError):
        DC(left=True)
    with pytest.raises(ValueError):
        Equalizer(bands_db=(0,) * 7)


def test_small_edit_in_a_long_generated_document_uses_bounded_reads() -> None:
    class LongAudio:
        frames = 10**9

        def __init__(self) -> None:
            self.requested: list[int] = []

        def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
            cancel.check()
            assert 0 <= start < start + count <= self.frames
            self.requested.append(count)
            return b"".join(
                struct.pack("<hh", (frame % 30000) - 15000, 42)
                for frame in range(start, start + count)
            )

    source = LongAudio()
    selection = region(800_000_000, 800_000_101)
    for effect in (DC(), Normalize(), Reverse(), Equalizer()):
        output = b"".join(
            render_effect(
                source, selection, effect, CancellationToken(), chunk_frames=17
            )
        )
        assert len(output) == 101 * 4
    assert max(source.requested) <= 4096


def test_cancel_during_preparation_publishes_no_chunks() -> None:
    class CancellingAudio(MemoryAudio):
        def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
            result = super().read(start, count, cancel)
            cancel.cancel()
            return result

    for effect in (DC(), Normalize(), Reverse(), Equalizer(), Gain()):
        source = CancellingAudio([(13, 21)] * 5000)
        stream = render_effect(source, region(0, 5000), effect, CancellationToken())
        with pytest.raises(JobCancelled):
            next(stream)
