"""Materialize removed noise once for ordinary playback and checked export."""

from collections.abc import Iterator
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.audio import AudioPiece, AudioSnapshot
from openaudiocopy.core.editor.noise import removed_noise
from openaudiocopy.core.models.emphasis import select_regions
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.spectral.model import Progress

from .document import Edit
from .storage import PcmStorage


def prepare_removed_noise(
    storage: PcmStorage,
    edit: Edit,
    region: SampleRange,
    cancel: CancellationToken,
    *,
    channels: int,
    progress: Progress | None = None,
) -> AudioSnapshot:
    def blocks() -> Iterator[bytes]:
        done = 0
        for block in removed_noise(
            edit.before, edit.after, region, cancel, channels=channels
        ):
            done += len(block) // 4
            if progress is not None:
                progress(done, region.frames)
            yield block

    audio = storage.append(blocks(), region.frames, cancel)
    return replace(
        audio,
        emphasis=select_regions(edit.before.emphasis, region.start, region.end),
    )


def positioned_noise(
    audio: AudioSnapshot, region: SampleRange, original: AudioSnapshot
) -> AudioSnapshot:
    """Keep the audition playhead in document coordinates without storing silence."""
    pieces = []
    if region.start:
        pieces.append(AudioPiece(None, 0, region.start))
    pieces.extend(audio.pieces)
    if region.end < original.frames:
        pieces.append(AudioPiece(None, 0, original.frames - region.end))
    return AudioSnapshot(tuple(pieces), emphasis=original.emphasis)
