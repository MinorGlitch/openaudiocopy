import math
from dataclasses import replace

import pytest

from openaudiocopy.application.editor.document import AudioDocument
from openaudiocopy.application.editor.storage import PcmStorage
from openaudiocopy.audiofiles.metadata import FileMetadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.audio import AudioPiece, AudioSnapshot
from openaudiocopy.core.editor.effects import (
    Echo,
    Flanger,
    Phaser,
    Reverb,
    Smooth,
    render_effect,
)
from openaudiocopy.core.editor.emphasis import effect_emphasis
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.playback.emphasis import stream_audible

from .effect_helpers import MemoryAudio, region


@pytest.mark.parametrize(
    "effect", [Echo(gain_percent=0), Reverb(gains_percent=(0,) * 6)]
)
def test_no_op_preserves_intervals_and_audible_pcm(effect: Echo | Reverb) -> None:
    source = MemoryAudio([(i, -i) for i in range(400)])
    cancel = CancellationToken()
    storage = PcmStorage()
    audio = storage.append((source.pcm,), 400, cancel)
    audio = replace(
        audio,
        emphasis=(
            EmphasisRegion(0, 200, Emphasis.PRESENT),
            EmphasisRegion(200, 400, Emphasis.ABSENT),
        ),
    )
    document = AudioDocument(storage, audio, FileMetadata(AudioTags()))
    selected = region(0, 400)
    edit = document.prepare(
        selected,
        render_effect(audio, selected, effect, cancel),
        400,
        "No-op delay",
        cancel,
        effect=effect,
    )
    assert edit.after.emphasis == audio.emphasis
    assert edit.after.read(0, 400, cancel) == source.pcm
    before, after = [], []
    stream_audible(audio, (selected,), audio.emphasis, cancel, before.append)
    stream_audible(edit.after, (selected,), edit.after.emphasis, cancel, after.append)
    assert b"".join(before) == b"".join(after)


@pytest.mark.parametrize(
    "effect",
    [
        Echo(delay_frames=50),
        Phaser(delay_frames=50),
        Reverb(delays_frames=(0, 50, 12, 40, 1, 3), gains_percent=(20, 70, 0, 0, 0, 0)),
        Smooth(),
        Flanger(delay_frames=50, period_frames=19),
        Echo(delay_frames=0),
        Flanger(delay_frames=0),
    ],
)
def test_each_output_state_follows_contributing_samples(
    effect: Echo | Phaser | Reverb | Smooth | Flanger,
) -> None:
    raw = MemoryAudio([(i, -i) for i in range(400)])
    audio = AudioSnapshot(
        (AudioPiece(raw, 0, 400),),
        emphasis=(
            EmphasisRegion(0, 100, Emphasis.PRESENT),
            EmphasisRegion(100, 200, Emphasis.ABSENT),
            EmphasisRegion(200, 400, Emphasis.PRESENT),
        ),
    )
    selected = region(20, 390)
    result = effect_emphasis(audio, selected, effect)
    actual = [r.status for r in result for _ in range(r.end - r.start)]
    expected = []
    for position in range(selected.start, selected.end):
        inputs = {position}
        if isinstance(effect, Flanger):
            phase = ((position - selected.start) % effect.period_frames) * (
                2 * math.pi / effect.period_frames
            )
            delta = int((math.sin(phase) + 1) * 0.5 * effect.delay_frames)
            inputs.add(position - effect.delay_frames + delta)
        elif isinstance(effect, Smooth):
            inputs.update(range(position - 2, position + 3))
        else:
            inputs.add(
                position - (50 if isinstance(effect, Reverb) else effect.delay_frames)
            )
        states = {
            Emphasis.ABSENT if 100 <= point < 200 else Emphasis.PRESENT
            for point in inputs
            if 0 <= point < 400
        }
        expected.append(next(iter(states)) if len(states) == 1 else Emphasis.CONFLICT)
    assert actual == expected
