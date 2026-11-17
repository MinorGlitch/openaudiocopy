"""Move emphasis intervals with sample-order edits; amplitude edits retain them."""

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.emphasis import EmphasisRegion, select_regions
from openaudiocopy.core.models.units import SampleRange

from .audio import AudioSnapshot
from .effects import (
    Echo,
    Effect,
    Flanger,
    Phaser,
    ReplaceFrequencies,
    Reverb,
    Reverse,
    Smooth,
)
from .temporal_emphasis import temporal_emphasis


def effect_emphasis(
    source: AudioSnapshot,
    region: SampleRange,
    effect: Effect,
    cancel: CancellationToken | None = None,
) -> tuple[EmphasisRegion, ...]:
    selected = select_regions(source.emphasis, region.start, region.end)
    if selected and isinstance(effect, (Echo, Flanger, Phaser, Reverb, Smooth)):
        return temporal_emphasis(
            source.emphasis, region, effect, cancel or CancellationToken()
        )
    if selected and isinstance(effect, ReplaceFrequencies):
        context = select_regions(
            source.emphasis,
            max(0, region.start - 32_768),
            min(source.frames, region.end + 32_768),
        )
        if len({r.status for r in context}) > 1:
            raise ValueError(
                "Waveform replacement needs matching pre-emphasis across its source "
                "context. Use a corrected copy before this edit."
            )
    if not isinstance(effect, Reverse):
        return selected
    if effect.channels != 3 and len({r.status for r in selected}) > 1:
        raise ValueError(
            "Reversing one channel would put pre-emphasis at different positions "
            "in each channel. Use a corrected copy before this edit."
        )
    return tuple(
        EmphasisRegion(region.frames - r.end, region.frames - r.start, r.status)
        for r in reversed(selected)
    )
