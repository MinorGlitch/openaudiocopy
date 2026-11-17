"""Retain checked frame portions while recovery works on the remaining audio."""

from dataclasses import dataclass, replace

from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.models.recovery import ReconstructedSpan
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange

from .agreement import ReadAgreement


class ConflictingAudio(ValueError):
    """A later completed check contradicts audio accepted by an earlier check."""


def clip_portions(
    portions: tuple[PcmBlock, ...], source: SampleRange
) -> tuple[PcmBlock, ...]:
    return tuple(
        clipped for part in portions if (clipped := part.within(source)) is not None
    )


def clip_sources(
    sources: tuple[ReconstructedSpan, ...], portions: tuple[PcmBlock, ...]
) -> tuple[ReconstructedSpan, ...]:
    clipped = []
    index = 0
    for span in sources:
        while index < len(portions) and (
            portions[index].start + portions[index].frames <= span.source.start
        ):
            index += 1
        for part_index in range(index, len(portions)):
            portion = portions[part_index]
            if portion.start >= span.source.end:
                break
            first = max(span.source.start, portion.start)
            last = min(span.source.end, portion.start + portion.frames)
            if first >= last:
                continue
            trimmed_words = (first - span.source.start) * 2
            clipped.append(
                ReconstructedSpan(
                    source=SampleRange(
                        SampleFramePosition(first), SampleFramePosition(last)
                    ),
                    observations=tuple(
                        replace(item, word_offset=item.word_offset + trimmed_words)
                        for item in span.observations
                    ),
                )
            )
    return tuple(clipped)


@dataclass(frozen=True, slots=True)
class ConfirmationUpdate:
    added: tuple[PcmBlock, ...]
    withdrawn: tuple[SampleRange, ...]


class ConfirmedAudio:
    """Bounded to one requested block, with no new acquisition or vote records."""

    def __init__(
        self, source: SampleRange, portions: tuple[PcmBlock, ...] = ()
    ) -> None:
        self.source = source
        self.portions = clip_portions(portions, source)

    def update(self, agreement: ReadAgreement) -> ConfirmationUpdate:
        incoming = tuple(
            replace(part, start=SampleFramePosition(part.start + self.source.start))
            for part in agreement.confirmed
        )
        additions = []
        index = 0
        # Check the complete result before accepting any new portion. A conflict
        # must not leave enough newly saved audio for Resume to skip the failure.
        for part in incoming:
            if (
                not part.observed
                or not part.pcm
                or len(part.pcm) % 4
                or part.start < self.source.start
                or part.start + part.frames > self.source.end
            ):
                raise ValueError("Confirmed audio exceeds its requested range")
            cursor = part.start
            end = SampleFramePosition(part.start + part.frames)
            while index < len(self.portions) and (
                self.portions[index].start + self.portions[index].frames <= cursor
            ):
                index += 1
            for old_index in range(index, len(self.portions)):
                old = self.portions[old_index]
                if old.start >= end:
                    break
                first = max(part.start, old.start)
                last = min(end, old.start + old.frames)
                if first >= last:
                    continue
                if (
                    part.pcm[(first - part.start) * 4 : (last - part.start) * 4]
                    != old.pcm[(first - old.start) * 4 : (last - old.start) * 4]
                ):
                    raise ConflictingAudio(
                        "Recovery results disagree on accepted audio"
                    )
                if cursor < first:
                    addition = part.within(
                        SampleRange(cursor, SampleFramePosition(first))
                    )
                    assert addition is not None
                    additions.append(addition)
                cursor = SampleFramePosition(last)
            if cursor < end:
                addition = part.within(SampleRange(cursor, end))
                assert addition is not None
                additions.append(addition)

        # A completed check supersedes the earlier partial result. Agreement
        # can disappear as more originals arrive; unioning old and new portions
        # would turn separate incomplete checks into an unsupported success.
        withdrawn = []
        index = 0
        for old in self.portions:
            cursor = old.start
            end = SampleFramePosition(old.start + old.frames)
            while index < len(incoming) and (
                incoming[index].start + incoming[index].frames <= cursor
            ):
                index += 1
            for part_index in range(index, len(incoming)):
                part = incoming[part_index]
                if part.start >= end:
                    break
                if cursor < part.start:
                    withdrawn.append(SampleRange(cursor, part.start))
                cursor = SampleFramePosition(min(end, part.start + part.frames))
            if cursor < end:
                withdrawn.append(SampleRange(cursor, end))

        self.portions = incoming
        return ConfirmationUpdate(added=tuple(additions), withdrawn=tuple(withdrawn))

    def agreement(self) -> ReadAgreement:
        unresolved = []
        cursor = self.source.start
        for part in self.portions:
            if cursor < part.start:
                unresolved.append(
                    SampleRange(
                        SampleFramePosition(cursor - self.source.start),
                        SampleFramePosition(part.start - self.source.start),
                    )
                )
            cursor = SampleFramePosition(part.start + part.frames)
        if cursor < self.source.end:
            unresolved.append(
                SampleRange(
                    SampleFramePosition(cursor - self.source.start),
                    SampleFramePosition(self.source.frames),
                )
            )
        if not unresolved:
            return ReadAgreement(
                pcm=b"".join(part.pcm for part in self.portions), unresolved=()
            )
        return ReadAgreement(
            pcm=None,
            unresolved=tuple(unresolved),
            portions=tuple(
                replace(part, start=SampleFramePosition(part.start - self.source.start))
                for part in self.portions
            ),
        )
