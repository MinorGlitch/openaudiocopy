import math
import random

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.editor.mixing import Mix, render_mix

from .effect_helpers import MemoryAudio, frames, region


def expected_mix(
    original: list[tuple[int, int]],
    clipboard: list[tuple[int, int]],
    settings: Mix,
) -> list[tuple[int, int]]:
    original_end = settings.original_end
    if original_end is None:
        original_end = settings.original_start
    clipboard_end = settings.clipboard_end
    if clipboard_end is None:
        clipboard_end = settings.clipboard_start
    starts = [
        int(settings.original_start * 32768),
        int(settings.clipboard_start * 32768),
    ]
    ends = [int(original_end * 32768), int(clipboard_end * 32768)]
    denominator = max(1, len(original) - 1)
    result = []
    for position, (old, new) in enumerate(zip(original, clipboard, strict=True)):
        weights = [
            (start * (denominator - position) + end * position) // denominator
            for start, end in zip(starts, ends, strict=True)
        ]
        mixed = list(old)
        for channel in (0, 1):
            if settings.channels & (1 << channel):
                value = math.trunc(
                    (old[channel] * weights[0] + new[channel] * weights[1]) / 32768
                )
                mixed[channel] = max(-32768, min(32767, value))
        result.append((mixed[0], mixed[1]))
    return result


@pytest.mark.parametrize("chunk", [1, 7, 257, 65536])
@pytest.mark.parametrize("channels", [1, 2, 3])
def test_mix_matches_integer_reference_and_preserves_selection(
    chunk: int, channels: int
) -> None:
    randomizer = random.Random(317)
    original = [
        tuple(randomizer.randint(-32768, 32767) for _ in range(2)) for _ in range(573)
    ]
    incoming = [
        tuple(randomizer.randint(-32768, 32767) for _ in range(2)) for _ in range(561)
    ]
    # Explicit tuple values keep this fixture's stereo format visible to typing.
    original = [(left, right) for left, right in original]
    incoming = [(left, right) for left, right in incoming]
    source = MemoryAudio(original)
    clipboard = MemoryAudio(incoming)
    before = source.pcm, clipboard.pcm
    settings = Mix(
        original_start=0.1,
        original_end=1.75,
        clipboard_start=1.9,
        clipboard_end=0,
        channels=channels,
    )
    output = list(
        render_mix(
            source,
            region(9, 570),
            clipboard,
            settings,
            CancellationToken(),
            chunk_frames=chunk,
        )
    )
    assert frames(b"".join(output)) == expected_mix(original[9:570], incoming, settings)
    assert all(0 < len(block) <= chunk * 4 for block in output)
    assert (source.pcm, clipboard.pcm) == before
    assert all(9 <= start < start + count <= 570 for start, count in source.reads)
    assert all(0 <= start < start + count <= 561 for start, count in clipboard.reads)


def test_mix_equal_balance_rounds_toward_zero_and_clips() -> None:
    original = MemoryAudio([(0, 0), (32767, -32768)])
    clipboard = MemoryAudio([(1, -1), (32767, -32768)])
    default = b"".join(
        render_mix(original, region(0, 2), clipboard, Mix(), CancellationToken())
    )
    assert frames(default) == [(0, 0), (32767, -32768)]
    amplified = b"".join(
        render_mix(original, region(0, 2), clipboard, Mix(1, 1), CancellationToken())
    )
    assert frames(amplified) == [(1, -1), (32767, -32768)]


def test_mix_ramp_reaches_endpoints_and_single_frame_uses_start() -> None:
    original = MemoryAudio([(1000, -1000)] * 3)
    clipboard = MemoryAudio([(-1000, 1000)] * 3)
    settings = Mix(1, 0, 0, 1)
    pcm = b"".join(
        render_mix(original, region(0, 3), clipboard, settings, CancellationToken())
    )
    assert frames(pcm) == [(1000, -1000), (0, 0), (-1000, 1000)]
    pcm = b"".join(
        render_mix(original, region(1, 2), clipboard, settings, CancellationToken())
    )
    assert frames(pcm) == [(1000, -1000)]


def test_mix_validates_lengths_and_cancellation() -> None:
    source = MemoryAudio([(100, -100)] * 32)
    clipboard = MemoryAudio([(20, -20)] * 8)
    with pytest.raises(ValueError, match="shorter"):
        list(render_mix(source, region(0, 9), clipboard, Mix(), CancellationToken()))
    assert not source.reads and not clipboard.reads

    cancel = CancellationToken()
    observed = []

    def update(done: int, total: int) -> None:
        observed.append((done, total))
        cancel.cancel()

    iterator = render_mix(
        source, region(8, 16), clipboard, Mix(), cancel, chunk_frames=2, progress=update
    )
    assert len(next(iterator)) == 8
    with pytest.raises(JobCancelled):
        next(iterator)
    assert observed == [(2, 8)]
    assert len(source.reads) == len(clipboard.reads) == 1


def test_mix_rejects_short_clipboard_reads() -> None:
    class ShortAudio(MemoryAudio):
        def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
            return super().read(start, count, cancel)[:-1]

    source = MemoryAudio([(100, -100)] * 8)
    clipboard = ShortAudio([(50, -50)] * 8)
    with pytest.raises(ValueError, match="incomplete"):
        list(render_mix(source, region(0, 8), clipboard, Mix(), CancellationToken()))


@pytest.mark.parametrize(
    "settings",
    [
        {"channels": 0},
        {"original_start": -1},
        {"clipboard_start": float("nan")},
        {"original_end": float("inf")},
        {"clipboard_end": 17},
    ],
)
def test_mix_rejects_invalid_settings(settings: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        Mix(**settings)  # type: ignore[arg-type]
