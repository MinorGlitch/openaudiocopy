"""Read neighboring samples for database checks without making output depend on them."""

from dataclasses import dataclass

import numpy as np

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadSession
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.units import (
    FRAME_BYTES,
    FRAMES_PER_SECTOR,
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorCount,
)
from openaudiocopy.core.verification.accuraterip.pressings import PressingChecksums

from .samples import PcmBlock, read_samples
from .secure.alignment import SEARCH_FRAMES, holds_position, locate
from .sequential import ShortReadError

# Read failures that leave the context's positions unknown. Others, such as
# lost media, end the pass.
CONTEXT_READ_FAILURES = (
    DeviceErrorCode.READ_FAILED,
    DeviceErrorCode.TIMEOUT,
    DeviceErrorCode.OUT_OF_RANGE,
    DeviceErrorCode.INVALID_RESPONSE,
    DeviceErrorCode.UNSUPPORTED,
)
# Delivered audio by which an aligned context is placed, as much as the secure
# reader repeats of the block before each command. Where the delivered audio
# beside the context is silent, it is taken from where the audio first
# changes after the context before the track, or up to where it last changes
# before the context after it: silence shows no position.
JUNCTION_FRAMES = 2 * FRAMES_PER_SECTOR
# How far beyond the context and the delivered audio an aligned context read
# reaches, so that it holds both wherever the command began within the
# distance the secure reader searches.
GUARD_FRAMES = max(SEARCH_FRAMES, FRAMES_PER_SECTOR)


def read_verification_context(
    session: ReadSession | None,
    checksum: PressingChecksums | None,
    requested: SampleRange,
    available: SampleRange,
    media_id: str,
    block_sectors: SectorCount,
    correction: SampleFrameOffset,
    cancel: CancellationToken,
) -> None:
    """These reads contribute only to complete database-checksum comparisons.

    They never enter the output, secure-reader history or repair source. Failure
    leaves their positions unknown; cancellation and lost media still propagate.
    """
    if session is None or checksum is None or not requested.frames:
        return

    try:
        for block in read_samples(
            session,
            requested,
            available,
            media_id,
            block_sectors,
            cancel,
            correction=correction,
            missing=MissingSamples.PAD_SILENCE,
        ):
            checksum.update(block.start, block.pcm, observed=block.observed)
    except ShortReadError:
        pass
    except DeviceError as error:
        if error.code not in CONTEXT_READ_FAILURES:
            raise
    cancel.check()


@dataclass(frozen=True, slots=True)
class _ContextRead:
    """Checksum context read in one command together with the audio it adjoins."""

    # The context it is to supply, in output frames.
    context: SampleRange
    # Where its audio begins had the command begun at its address.
    start: SampleFramePosition
    pcm: bytes


class AlignedContext:
    """Checksum context for audio that a drive without accurate stream delivered.

    Such a drive begins each command some frames from its address, and the
    secure reader aligned the audio it delivered. A plain read of the context
    would not continue that audio, so its pressing checksums would be wrong.
    Each side of the context is read in one command that also holds delivered
    audio next to it, and is placed where that audio lies in it. Context that
    cannot be placed so is left unread: the pressing offsets that need it are
    reported as not checked.

    The context before the required audio is read first, as without
    alignment. It is placed once the audio it adjoins has been delivered, and
    the delivered audio is held from the checksums until then, so that they
    receive the audio in order.
    """

    def __init__(
        self,
        session: ReadSession | None,
        checksum: PressingChecksums,
        required: SampleRange,
        available: SampleRange,
        media_id: str,
        max_sectors: SectorCount,
        correction: SampleFrameOffset,
        cancel: CancellationToken,
    ) -> None:
        self._session = session
        self._checksum = checksum
        self._available = available
        self._media_id = media_id
        self._max_sectors = max_sectors
        self._correction = correction
        self._cancel = cancel

        # The output frames whose source the drive can read.
        self._readable = SampleRange(
            SampleFramePosition(available.start - correction),
            SampleFramePosition(available.end - correction),
        )
        self._context_before = _within(
            checksum.extent.start, required.start, self._readable
        )
        self._context_after = _within(required.end, checksum.extent.end, self._readable)
        # The delivered audio in which each side's junction is looked for: as
        # much as one command can read together with the context.
        self._head = _within(
            required.start,
            required.start + self._reach(self._context_before),
            required,
        )
        self._tail = _within(
            required.end - self._reach(self._context_after),
            required.end,
            required,
        )

        self._before: _ContextRead | None = None
        # Delivered audio not yet given to the checksums.
        self._held: list[PcmBlock] = []
        self._head_audio: list[PcmBlock] = []
        self._tail_audio: list[PcmBlock] = []

    def read_before(self) -> None:
        """Read the context before the required audio and hold it."""
        if self._context_before is None or self._head is None:
            return

        self._before = self._read(self._context_before, self._head)

    def update(self, block: PcmBlock) -> None:
        """Give delivered audio to the checksums, after the context before it."""
        for extent, audio in (
            (self._head, self._head_audio),
            (self._tail, self._tail_audio),
        ):
            if extent is None:
                continue
            part = block.within(extent)
            if part is not None:
                audio.append(part)

        if self._before is None:
            self._checksum.update(block.start, block.pcm, observed=block.observed)
            return

        self._held.append(block)
        assert self._head is not None
        if block.start + block.frames >= self._head.end:
            self._release()

    def read_after(self) -> None:
        """Read the context after the required audio and place it."""
        if self._before is not None:
            self._release()

        delivered = _joined(self._tail_audio, self._tail)
        if self._context_after is not None and delivered is not None:
            junction = _last_junction(delivered)
            extent = SampleRange(
                junction.start, SampleFramePosition(junction.start + junction.frames)
            )
            read = self._read(self._context_after, extent)
            if read is not None:
                self._give(read, junction)
        self._cancel.check()

    def _release(self) -> None:
        """Place the held context, then give it and the held audio in order."""
        before = self._before
        assert before is not None
        self._before = None

        delivered = _joined(self._head_audio, self._head)
        if delivered is not None:
            self._give(before, _first_junction(delivered))
        for block in self._held:
            self._checksum.update(block.start, block.pcm, observed=block.observed)
        self._held.clear()

    def _give(self, read: _ContextRead, junction: PcmBlock) -> None:
        placed = _placed(read, junction)
        if placed is not None:
            self._checksum.update(placed.start, placed.pcm, observed=True)

    def _reach(self, context: SampleRange | None) -> int:
        """Return how much delivered audio one command can read with a context."""
        if context is None:
            return 0

        # Two sectors are kept for a span that does not begin or end with one.
        frames = (self._max_sectors - 2) * FRAMES_PER_SECTOR
        reach = frames - context.frames - 2 * GUARD_FRAMES
        if reach < JUNCTION_FRAMES:
            return 0
        return reach

    def _read(
        self, context: SampleRange, delivered: SampleRange
    ) -> _ContextRead | None:
        """Read a context and delivered audio beside it in one command.

        None when the command failed.
        """
        if self._session is None:
            return None

        span = SampleRange(
            SampleFramePosition(
                max(
                    self._readable.start,
                    min(context.start, delivered.start) - GUARD_FRAMES,
                )
            ),
            SampleFramePosition(
                min(self._readable.end, max(context.end, delivered.end) + GUARD_FRAMES)
            ),
        )

        try:
            blocks = list(
                read_samples(
                    self._session,
                    span,
                    self._available,
                    self._media_id,
                    self._max_sectors,
                    self._cancel,
                    correction=self._correction,
                    missing=MissingSamples.PAD_SILENCE,
                )
            )
        except ShortReadError:
            return None
        except DeviceError as error:
            if error.code not in CONTEXT_READ_FAILURES:
                raise
            return None

        if len(blocks) != 1:
            # Commands that began at different distances from their address.
            return None
        return _ContextRead(context=context, start=span.start, pcm=blocks[0].pcm)


def _within(first: int, last: int, bounds: SampleRange) -> SampleRange | None:
    """Return the frames from one to another within bounds, or None for none."""
    first = max(first, bounds.start)
    last = min(last, bounds.end)
    if first >= last:
        return None
    return SampleRange(SampleFramePosition(first), SampleFramePosition(last))


def _joined(blocks: list[PcmBlock], extent: SampleRange | None) -> PcmBlock | None:
    """Return the delivered audio of an extent, or None when any is missing."""
    if extent is None:
        return None

    pcm = b"".join(block.pcm for block in blocks)
    if not all(block.observed for block in blocks):
        return None
    if len(pcm) != extent.frames * FRAME_BYTES:
        return None
    return PcmBlock(extent.start, pcm, observed=True)


def _first_junction(audio: PcmBlock) -> PcmBlock:
    """Return delivered audio from just before where it first changes."""
    frames = np.frombuffer(audio.pcm, dtype="<u4")
    changed = np.flatnonzero(frames != frames[0])
    begin = 0
    if changed.size:
        begin = int(changed[0]) - 1
    end = min(frames.size, begin + JUNCTION_FRAMES)
    return _part(audio, begin, end)


def _last_junction(audio: PcmBlock) -> PcmBlock:
    """Return delivered audio up to just after where it last changes."""
    frames = np.frombuffer(audio.pcm, dtype="<u4")
    changed = np.flatnonzero(frames != frames[-1])
    end = frames.size
    if changed.size:
        end = int(changed[-1]) + 2
    begin = max(0, end - JUNCTION_FRAMES)
    return _part(audio, begin, end)


def _part(audio: PcmBlock, begin: int, end: int) -> PcmBlock:
    return PcmBlock(
        SampleFramePosition(audio.start + begin),
        audio.pcm[begin * FRAME_BYTES : end * FRAME_BYTES],
        observed=True,
    )


def _placed(read: _ContextRead, junction: PcmBlock) -> PcmBlock | None:
    """Cut the context out of its read where the read holds the junction.

    None when the junction is not there exactly, or the read does not hold
    the whole context at that place.
    """
    expected = (junction.start - read.start) * FRAME_BYTES
    if holds_position(junction.pcm):
        found = locate(read.pcm, junction.pcm, expected)
        if not found.exact or found.offset < 0:
            return None
        shift = found.offset - expected
    else:
        # The delivered audio is one value. The read shows nothing of where
        # it lies unless it is that value as far as a shift could reach.
        first = min(read.context.start, junction.start) - read.start
        last = max(read.context.end, junction.start + junction.frames) - read.start
        reach = read.pcm[
            max(0, first - GUARD_FRAMES) * FRAME_BYTES : (last + GUARD_FRAMES)
            * FRAME_BYTES
        ]
        if holds_position(reach + junction.pcm):
            return None
        shift = 0

    begin = (read.context.start - read.start) * FRAME_BYTES + shift
    end = begin + read.context.frames * FRAME_BYTES
    if begin < 0 or end > len(read.pcm):
        return None
    return PcmBlock(read.context.start, read.pcm[begin:end], observed=True)
