"""The ordinary offline editor example exercises the new operations unchanged."""

from pathlib import Path

import pytest

from openaudiocopy.application.editor.clipboard import (
    prepare_mix,
    prepare_template_replacement,
)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.effects import (
    Echo,
    Effect,
    Flanger,
    Phaser,
    ReplaceFrequencies,
    Reverb,
    Smooth,
    render_effect,
)
from openaudiocopy.core.editor.mixing import Mix
from openaudiocopy.core.editor.peaks import scan_peak
from openaudiocopy.demo.editor import example_document

from .effect_helpers import region


@pytest.mark.parametrize(
    "effect", [Echo(), Phaser(), Flanger(), Reverb(), Smooth(), ReplaceFrequencies()]
)
def test_offline_example_preview_preserves_surroundings_and_undo(
    effect: Effect,
    tmp_path: Path,
) -> None:
    cancel = CancellationToken()
    doc = example_document(cancel, tmp_path)
    source = doc.snapshot
    selected = region(88200, 88208)
    edit = doc.prepare(
        selected,
        render_effect(source, selected, effect, cancel),
        selected.frames,
        type(effect).__name__,
        cancel,
        effect=effect,
    )
    assert doc.snapshot is source
    assert edit.after.frames == source.frames
    assert edit.after.read(88100, 100, cancel) == source.read(88100, 100, cancel)
    assert edit.after.read(88208, 100, cancel) == source.read(88208, 100, cancel)
    doc.commit(edit)
    doc.undo()
    assert doc.snapshot is source


def test_offline_example_clipboard_and_peak_tools(tmp_path: Path) -> None:
    cancel = CancellationToken()
    doc = example_document(cancel, tmp_path)
    original = doc.snapshot
    peak = scan_peak(original, cancel)
    assert peak is not None and peak.frame == 88200 and peak.sample == 30000
    clip = original.slice(88100, 200)
    edit = prepare_mix(doc, clip, region(132200, 132400), Mix(), cancel)
    doc.commit(edit)
    doc.undo()
    assert doc.snapshot is original
    match = prepare_template_replacement(doc, clip, region(88110, 88310), cancel)
    assert match.match.region == region(88100, 88300)
    assert match.match.score == 0
    assert doc.snapshot is original
