import struct

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.effects import Effect, render_effect
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange


class MemoryAudio:
    def __init__(self, frames: list[tuple[int, int]]) -> None:
        self.pcm = b"".join(struct.pack("<hh", *frame) for frame in frames)
        self.frames = len(frames)
        self.reads: list[tuple[int, int]] = []

    def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
        cancel.check()
        assert 0 <= start <= start + count <= self.frames
        assert count <= 65_536
        self.reads.append((start, count))
        return self.pcm[start * 4 : (start + count) * 4]


def region(first: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(first), SampleFramePosition(end))


def frames(pcm: bytes) -> list[tuple[int, int]]:
    return list(struct.iter_unpack("<hh", pcm))


def apply(
    source: MemoryAudio,
    effect: Effect,
    first: int = 0,
    end: int | None = None,
    chunk: int = 16384,
) -> bytes:
    selection = region(first, source.frames if end is None else end)
    output = list(
        render_effect(
            source, selection, effect, CancellationToken(), chunk_frames=chunk
        )
    )
    assert all(0 < len(block) <= chunk * 4 and len(block) % 4 == 0 for block in output)
    assert sum(map(len, output)) == selection.frames * 4
    return b"".join(output)
