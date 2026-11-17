"""Apply verified word corrections to bounded copies of addressed PCM blocks."""

from bisect import bisect_left

from openaudiocopy.core.extraction.samples import PcmBlock

from .analysis import RepairPlan


class AudioPatch:
    def __init__(self, plan: RepairPlan) -> None:
        self.changes = plan.corrections
        self.positions = tuple(change.word for change in self.changes)
        if self.positions != tuple(sorted(set(self.positions))):
            raise ValueError("Repair corrections must be unique and ordered")

    def apply(self, block: PcmBlock) -> PcmBlock:
        first = bisect_left(self.positions, block.start * 2)
        last = bisect_left(self.positions, (block.start + block.frames) * 2)
        if first == last:
            return block
        if not block.observed:
            raise ValueError("Cannot repair unobserved source samples")

        data = bytearray(block.pcm)
        for change in self.changes[first:last]:
            offset = (change.word - block.start * 2) * 2
            previous = int.from_bytes(data[offset : offset + 2], "little")
            data[offset : offset + 2] = (previous ^ change.xor_value).to_bytes(
                2, "little"
            )
        return PcmBlock(block.start, bytes(data), block.observed)
