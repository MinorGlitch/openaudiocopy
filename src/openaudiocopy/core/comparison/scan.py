"""Stream exact stereo-frame differences while retaining a bounded region list."""

from collections.abc import Callable, Iterable, Iterator

from openaudiocopy.core.control import CancellationToken

from .model import CompareOptions, Difference, DifferenceKind, ScanResult, region


class _Frames:
    def __init__(self, blocks: Iterable[bytes], cancel: CancellationToken) -> None:
        self.blocks: Iterator[bytes] = iter(blocks)
        self.pending = b""
        self.cancel = cancel

    def read(self, count: int) -> bytes:
        needed = count * 4
        parts = bytearray()
        while len(parts) < needed:
            self.cancel.check()
            if not self.pending:
                try:
                    self.pending = next(self.blocks)
                except StopIteration as error:
                    raise ValueError(
                        "Audio ended before its declared length"
                    ) from error
            take = min(needed - len(parts), len(self.pending))
            parts.extend(self.pending[:take])
            self.pending = self.pending[take:]
        return bytes(parts)

    def finish(self) -> None:
        if self.pending:
            raise ValueError("Audio exceeds its declared length")
        for block in self.blocks:
            self.cancel.check()
            if block:
                raise ValueError("Audio exceeds its declared length")
        self.cancel.check()


class _Regions:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.items: list[Difference] = []
        self.count = 0
        self.last: Difference | None = None

    def add(self, item: Difference) -> None:
        previous = self.last
        if (
            previous is not None
            and previous.kind == item.kind
            and all(
                (a is None and b is None)
                or (a is not None and b is not None and a.end == b.start)
                for a, b in (
                    (previous.first, item.first),
                    (previous.second, item.second),
                )
            )
        ):
            item = Difference(
                item.kind,
                region(previous.first.start, item.first.end)
                if previous.first is not None and item.first is not None
                else None,
                region(previous.second.start, item.second.end)
                if previous.second is not None and item.second is not None
                else None,
            )
            if self.count <= self.limit:
                self.items[-1] = item
        else:
            self.count += 1
            if len(self.items) < self.limit:
                self.items.append(item)
        self.last = item


def compare_pcm(
    first: Iterable[bytes],
    second: Iterable[bytes],
    first_frames: int,
    second_frames: int,
    options: CompareOptions,
    cancel: CancellationToken,
    *,
    offset: int = 0,
    progress: Callable[[int, int], None] = lambda *_: None,
) -> ScanResult:
    if (
        type(first_frames) is not int
        or first_frames < 0
        or type(second_frames) is not int
        or second_frames < 0
        or type(offset) is not int
        or not -first_frames <= offset <= second_frames
    ):
        raise ValueError("Invalid comparison lengths or offset")
    readers = (_Frames(first, cancel), _Frames(second, cancel))
    collected = _Regions(options.max_regions)
    starts = (max(0, -offset), max(0, offset))
    overlap = min(first_frames - starts[0], second_frames - starts[1])
    done = 0
    total = first_frames + second_frames

    def consume(side: int, count: int) -> bytes:
        nonlocal done
        block = readers[side].read(count)
        done += count
        progress(done, total)
        return block

    def unmatched(side: int, start: int, stop: int) -> None:
        if stop <= start:
            return
        selected = region(start, stop)
        collected.add(
            Difference(
                DifferenceKind.FIRST_ONLY if side == 0 else DifferenceKind.SECOND_ONLY,
                selected if side == 0 else None,
                selected if side == 1 else None,
            )
        )
        remaining = stop - start
        while remaining:
            count = min(remaining, options.chunk_frames)
            consume(side, count)
            remaining -= count

    unmatched(0, 0, starts[0])
    unmatched(1, 0, starts[1])
    mismatched = 0
    position = 0
    while position < overlap:
        cancel.check()
        count = min(options.chunk_frames, overlap - position)
        a, b = consume(0, count), consume(1, count)
        if a != b:
            begin = None
            words_a, words_b = memoryview(a).cast("I"), memoryview(b).cast("I")
            for index in range(count + 1):
                different = index < count and words_a[index] != words_b[index]
                if different:
                    mismatched += 1
                    if begin is None:
                        begin = index
                elif begin is not None:
                    collected.add(
                        Difference(
                            DifferenceKind.DIFFERENT,
                            region(
                                starts[0] + position + begin,
                                starts[0] + position + index,
                            ),
                            region(
                                starts[1] + position + begin,
                                starts[1] + position + index,
                            ),
                        )
                    )
                    begin = None
        position += count
    unmatched(0, starts[0] + overlap, first_frames)
    unmatched(1, starts[1] + overlap, second_frames)
    readers[0].finish()
    readers[1].finish()
    cancel.check()
    return ScanResult(
        offset=offset,
        first_frames=first_frames,
        second_frames=second_frames,
        compared_frames=overlap,
        mismatched_frames=mismatched,
        first_unmatched=first_frames - overlap,
        second_unmatched=second_frames - overlap,
        regions=tuple(collected.items),
        region_count=collected.count,
    )
