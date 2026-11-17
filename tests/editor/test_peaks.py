import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.editor.peaks import scan_peak

from .effect_helpers import MemoryAudio, region


@pytest.mark.parametrize("chunk", [1, 17, 588, 16384, 65536])
def test_peak_in_right_channel_tail_includes_minimum_signed_sample(chunk: int) -> None:
    samples = [(32767, 0)] + [(0, 0)] * 588 + [(0, -32768)]
    source = MemoryAudio(samples)
    result = scan_peak(source, CancellationToken(), chunk_frames=chunk)
    assert result is not None
    assert (result.frame, result.sample, result.channel, result.magnitude) == (
        589,
        -32768,
        1,
        32768,
    )
    assert result.selection_range == region(586, 590)
    assert result.audition_range == region(0, 590)
    assert source.pcm == MemoryAudio(samples).pcm


def test_peak_selection_and_audition_use_distinct_original_intervals() -> None:
    source = MemoryAudio([(0, 0)] * 60000 + [(17000, -17000)] + [(0, 0)] * 60000)
    result = scan_peak(source, CancellationToken())
    assert result is not None
    assert result.frame == 60000 and result.channel == 0
    assert result.selection_range == region(59997, 60005)
    assert result.audition_range == region(15900, 104100)


@pytest.mark.parametrize(
    "channels, position, channel", [(1, 3, 0), (2, 2, 1), (3, 2, 1)]
)
def test_peak_selection_channels_and_ties(
    channels: int, position: int, channel: int
) -> None:
    source = MemoryAudio([(32000, -32000), (0, 0), (0, -1000), (1000, 0), (1000, 1000)])
    result = scan_peak(
        source,
        CancellationToken(),
        region=region(1, 5),
        channels=channels,
        chunk_frames=1,
    )
    assert result is not None
    assert result.frame == position and result.channel == channel
    assert result.magnitude == 1000
    assert all(first >= 1 for first, _ in source.reads)


def test_silence_empty_audio_and_first_sample() -> None:
    assert scan_peak(MemoryAudio([]), CancellationToken()) is None
    assert scan_peak(MemoryAudio([(0, 0)] * 100), CancellationToken()) is None
    result = scan_peak(MemoryAudio([(-12, 0)]), CancellationToken())
    assert result is not None and result.frame == 0
    assert result.selection_range == result.audition_range == region(0, 1)


def test_peak_scan_cancels_without_returning_partial_maximum() -> None:
    source = MemoryAudio([(20000, 10000)] * 100)
    cancel = CancellationToken()
    updates = []

    def update(done: int, total: int) -> None:
        updates.append((done, total))
        cancel.cancel()

    with pytest.raises(JobCancelled):
        scan_peak(source, cancel, chunk_frames=7, progress=update)
    assert updates == [(7, 100)]
    assert source.reads == [(0, 7)]


def test_peak_scan_rejects_incomplete_audio() -> None:
    class ShortAudio(MemoryAudio):
        def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
            return super().read(start, count, cancel)[:-4]

    with pytest.raises(ValueError, match="incomplete"):
        scan_peak(ShortAudio([(10000, -10000)] * 20), CancellationToken())
