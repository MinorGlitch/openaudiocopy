"""Render repaired audio through the same checked outputs as extraction."""

from collections.abc import Callable, Iterator
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.repair.ctdb.patch import AudioPatch
from openaudiocopy.core.repair.ctdb.validation import validate_repaired
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.outputs.repair_audio import blocks

from .audio_render import RenderedAudio, render_outputs, spool_audio
from .repair_model import RepairProposal


def repaired_blocks(
    proposal: RepairProposal,
    cancel: CancellationToken,
) -> Iterator[PcmBlock]:
    context = proposal.context
    disc = context.database.disc
    program_range = SampleRange(
        SampleFramePosition(disc.start_sector * 588),
        SampleFramePosition((disc.start_sector + disc.sectors) * 588),
    )
    audio = CTDBAccumulator(disc)
    patch = AudioPatch(proposal.repair)

    for original in blocks(context.source, cancel):
        repaired = patch.apply(original)
        part = repaired.within(program_range)
        if part is not None:
            audio.update(part.start, part.pcm, observed=part.observed)
        yield repaired

    validate_repaired(audio, proposal.repair, proposal.recovery, cancel)


def render_repair(
    proposal: RepairProposal,
    directory: Path,
    cancel: CancellationToken,
    progress: Callable[[str], None],
    *,
    queue: EncodingQueue | None = None,
    registered: Callable[[str], None] | None = None,
    prepared: Callable[[str | None, RenderedAudio], None] | None = None,
) -> RenderedAudio:
    return render_outputs(
        proposal.context.plan,
        directory,
        cancel,
        progress,
        spool=lambda paths, token: spool_audio(
            proposal.context.plan, repaired_blocks(proposal, token), paths, token
        ),
        queue=queue,
        requires_replacement=prepared is not None,
        registered=registered,
        prepared=prepared,
    )
