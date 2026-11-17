"""Immutable audio assembled from shared, unchanged PCM intervals."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from uuid import uuid4

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.emphasis import (
    Emphasis,
    EmphasisRegion,
    merge_regions,
    select_regions,
    validate_regions,
)
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.spectral.model import AudioSamples

BLOCK_FRAMES = 16_384


@dataclass(frozen=True, slots=True)
class AudioPiece:
    source: AudioSamples | None
    start: int
    frames: int

    def __post_init__(self) -> None:
        if self.start < 0 or self.frames < 1:
            raise ValueError("An audio piece needs a positive, valid interval")
        if self.source is None:
            if self.start:
                raise ValueError("Silence has no source position")
        elif self.start + self.frames > self.source.frames:
            raise ValueError("Audio piece extends past its source")


def join_pieces(pieces: tuple[AudioPiece, ...]) -> tuple[AudioPiece, ...]:
    result: list[AudioPiece] = []
    for piece in pieces:
        previous = result[-1] if result else None
        if (
            previous
            and previous.source is piece.source
            and (
                piece.source is None or previous.start + previous.frames == piece.start
            )
        ):
            result[-1] = AudioPiece(
                source=previous.source,
                start=previous.start,
                frames=previous.frames + piece.frames,
            )
        else:
            result.append(piece)
    return tuple(result)


@dataclass(frozen=True, slots=True)
class AudioSnapshot:
    pieces: tuple[AudioPiece, ...]
    identifier: str = field(default_factory=lambda: uuid4().hex)
    frames: int = field(init=False)
    emphasis: tuple[EmphasisRegion, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "frames", sum(p.frames for p in self.pieces))
        validate_regions(self.emphasis, self.frames)

    def emphasis_regions(self, cancel: CancellationToken) -> tuple[EmphasisRegion, ...]:
        cancel.check()
        return self.emphasis

    def check_range(self, start: int, count: int) -> None:
        if type(start) is not int or type(count) is not int:
            raise ValueError("Audio positions must be whole stereo frames")
        if start < 0 or count < 0 or start + count > self.frames:
            raise ValueError("Selection is outside the audio")

    def slice(self, start: int, count: int) -> AudioSnapshot:
        self.check_range(start, count)
        pieces = []
        cursor = 0
        for piece in self.pieces:
            first = max(start, cursor)
            end = min(start + count, cursor + piece.frames)
            if first < end:
                offset = piece.start + first - cursor if piece.source else 0
                pieces.append(AudioPiece(piece.source, offset, end - first))
            cursor += piece.frames
            if cursor >= start + count:
                break
        return AudioSnapshot(
            tuple(pieces), emphasis=select_regions(self.emphasis, start, start + count)
        )

    def replace(self, region: SampleRange, audio: AudioSnapshot) -> AudioSnapshot:
        self.check_range(region.start, region.frames)
        before = self.slice(0, region.start)
        after = self.slice(region.end, self.frames - region.end)
        regions = []
        cursor = 0
        for part in (before, audio, after):
            states = part.emphasis
            if not states and part.frames:
                states = (EmphasisRegion(0, part.frames, Emphasis.UNKNOWN),)
            regions.extend(
                EmphasisRegion(r.start + cursor, r.end + cursor, r.status)
                for r in states
            )
            cursor += part.frames
        return AudioSnapshot(
            join_pieces(before.pieces + audio.pieces + after.pieces),
            emphasis=merge_regions(tuple(regions))
            if self.emphasis or audio.emphasis
            else (),
        )

    def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
        self.check_range(start, count)
        if count > 262_144:
            raise ValueError("Read audio in blocks of at most 262,144 frames")
        result = bytearray()
        for piece in self.slice(start, count).pieces:
            cancel.check()
            if piece.source is None:
                block = bytes(piece.frames * 4)
            else:
                block = piece.source.read(piece.start, piece.frames, cancel)
            if len(block) != piece.frames * 4:
                raise ValueError("Working audio contains a short read")
            result.extend(block)
        return bytes(result)

    def blocks(self, region: SampleRange, cancel: CancellationToken) -> Iterator[bytes]:
        self.check_range(region.start, region.frames)
        for start in range(region.start, region.end, BLOCK_FRAMES):
            cancel.check()
            yield self.read(start, min(BLOCK_FRAMES, region.end - start), cancel)

    def stream(
        self,
        ranges: tuple[SampleRange, ...],
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None:
        for region in ranges:
            for block in self.blocks(region, cancel):
                consume(block)
