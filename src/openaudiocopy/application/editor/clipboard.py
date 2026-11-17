"""Prepare clipboard edits with shared storage, exact undo and source metadata."""

from dataclasses import dataclass, replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.audio import AudioSnapshot
from openaudiocopy.core.editor.blend_emphasis import blend_emphasis
from openaudiocopy.core.editor.mixing import Mix, render_mix
from openaudiocopy.core.editor.templates import (
    TemplateMatch,
    render_replacement,
    search_template,
)
from openaudiocopy.core.models.emphasis import select_regions
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.spectral.model import Progress

from .document import AudioDocument, Edit


@dataclass(frozen=True, slots=True)
class MatchedEdit:
    edit: Edit
    match: TemplateMatch


def prepare_mix(
    document: AudioDocument,
    clipboard: AudioSnapshot,
    region: SampleRange,
    settings: Mix,
    cancel: CancellationToken,
    progress: Progress | None = None,
) -> Edit:
    before = document.snapshot
    before.check_range(region.start, region.frames)
    clipboard.check_range(0, region.frames)
    states = blend_emphasis(
        select_regions(before.emphasis, region.start, region.end),
        select_regions(clipboard.emphasis, 0, region.frames),
        region.frames,
        keep_original=settings.channels != 3
        or bool(settings.original_start or settings.original_end),
        keep_incoming=bool(settings.clipboard_start or settings.clipboard_end),
    )
    blocks = render_mix(before, region, clipboard, settings, cancel, progress=progress)
    replacement = document.storage.append(blocks, region.frames, cancel)
    replacement = replace(replacement, emphasis=states)
    return Edit(before, before.replace(region, replacement), "Paste Mix")


def prepare_template_replacement(
    document: AudioDocument,
    clipboard: AudioSnapshot,
    selection: SampleRange,
    cancel: CancellationToken,
    *,
    channels: int = 3,
    progress: Progress | None = None,
) -> MatchedEdit:
    before = document.snapshot
    match = search_template(
        before, clipboard, selection, cancel, channels=channels, progress=progress
    )
    if match is None:
        raise ValueError("Clipboard audio does not fit in the search range")
    region = match.region
    states = blend_emphasis(
        select_regions(before.emphasis, region.start, region.end),
        clipboard.emphasis,
        region.frames,
        keep_original=channels != 3,
        keep_incoming=True,
    )
    blocks = render_replacement(before, region, clipboard, cancel, channels=channels)
    replacement = document.storage.append(blocks, region.frames, cancel)
    replacement = replace(replacement, emphasis=states)
    edit = Edit(before, before.replace(region, replacement), "Find & Replace")
    return MatchedEdit(edit, match)
