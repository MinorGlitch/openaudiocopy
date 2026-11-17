from dataclasses import replace
from pathlib import Path

import pytest
from audio_codecs.helpers import decode, encode, pcm

from openaudiocopy.application.conversion.job import run_conversion
from openaudiocopy.application.conversion.model import WAVE_OUTPUT, ConversionOptions
from openaudiocopy.application.conversion.prepare import prepare_conversion
from openaudiocopy.application.editor.files import open_document, save_audio
from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.model import SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion
from openaudiocopy.core.models.encoding import (
    AlacSettings,
    AudioTags,
    Mp3Settings,
    OpusSettings,
    OutputPreset,
)
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.emphasis import DeemphasisFilter
from openaudiocopy.core.pcm.emphasis_tags import with_emphasis
from openaudiocopy.core.playback.emphasis import stream_audible
from openaudiocopy.encoding.queue import EncodingQueue


@pytest.mark.parametrize(
    "preset",
    [
        OutputPreset(),
        OutputPreset(settings=AlacSettings()),
        OutputPreset(settings=Mp3Settings()),
        OutputPreset(settings=OpusSettings()),
        WAVE_OUTPUT,
    ],
)
def test_all_codecs_use_shared_correction_and_do_not_repeat_it(
    tmp_path: Path, preset: OutputPreset
) -> None:
    audio = pcm(6000)
    source = tmp_path / "source.flac"
    encode(source, OutputPreset(), audio, AudioTags((("PRE_EMPHASIS", "1"),)))
    selected = replace(preset, deemphasis=True)
    cancel = CancellationToken()
    plan = prepare_conversion(
        (source,), tmp_path, ConversionOptions((selected,)), cancel
    )
    queue = EncodingQueue()
    try:
        result = run_conversion(plan, queue, cancel)
        assert result.status == "Completed", result.error
        task = result.tasks[0]
        assert task.validation is not None and task.validation.deemphasis_applied
        rendered = task.request.destination
        output = decode(rendered)
        if preset.lossless:
            assert output == DeemphasisFilter().process(audio)
        assert decode(source) == audio
        if preset.codec != "wav":
            state = FileSource.inspect(rendered).emphasis_regions(cancel)
            assert state == (EmphasisRegion(0, 6000, Emphasis.CORRECTED),)
            next_plan = prepare_conversion(
                (rendered,),
                tmp_path,
                ConversionOptions((replace(OutputPreset(), deemphasis=True),)),
                cancel,
            )
            second = run_conversion(next_plan, queue, cancel)
            assert second.status == "Completed", second.error
            assert decode(second.tasks[0].request.destination) == output
            assert second.tasks[0].validation is not None
            assert not second.tasks[0].validation.deemphasis_applied
    finally:
        queue.close()


def test_unknown_or_conflicting_source_cannot_claim_corrected_export(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.flac"
    encode(
        source, OutputPreset(), pcm(2000), AudioTags((("PRE_EMPHASIS", "conflict"),))
    )
    with pytest.raises(ValueError, match="Resolve pre-emphasis"):
        prepare_conversion(
            (source,),
            tmp_path,
            ConversionOptions((replace(OutputPreset(), deemphasis=True),)),
            CancellationToken(),
        )


def test_editor_preserves_intervals_through_deletion_save_and_audition(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.flac"
    audio = pcm(5000)
    regions = (
        EmphasisRegion(0, 2500, Emphasis.PRESENT),
        EmphasisRegion(2500, 5000, Emphasis.ABSENT),
    )
    encode(source, OutputPreset(), audio, with_emphasis(AudioTags(), regions))
    cancel = CancellationToken()
    document = open_document(source, cancel, working_directory=tmp_path)
    try:
        document.silence(
            SampleRange(SampleFramePosition(0), SampleFramePosition(1000)), 0
        )
        snapshot = document.snapshot
        assert snapshot.emphasis == (
            EmphasisRegion(0, 1500, Emphasis.PRESENT),
            EmphasisRegion(1500, 4000, Emphasis.ABSENT),
        )
        actual = bytearray()
        stream_audible(
            snapshot,
            (SampleRange(SampleFramePosition(0), SampleFramePosition(4000)),),
            snapshot.emphasis,
            cancel,
            actual.extend,
        )
        assert actual == DeemphasisFilter().process(audio[4000:10000]) + audio[10000:]
        saved = save_audio(
            snapshot, document.metadata.tags, tmp_path / "edit.flac", None, cancel
        )
        assert decode(saved.path) == audio[4000:]
        assert (
            FileSource.inspect(saved.path).emphasis_regions(cancel) == snapshot.emphasis
        )
        document.undo()
        assert document.snapshot.emphasis == regions
        document.silence(
            SampleRange(SampleFramePosition(1000), SampleFramePosition(1000)),
            100,
        )
        assert document.snapshot.emphasis == (
            EmphasisRegion(0, 1000, Emphasis.PRESENT),
            EmphasisRegion(1000, 1100, Emphasis.ABSENT),
            EmphasisRegion(1100, 2600, Emphasis.PRESENT),
            EmphasisRegion(2600, 5100, Emphasis.ABSENT),
        )
        assert document.snapshot.read(1000, 100, cancel) == bytes(400)
    finally:
        del document


@pytest.mark.parametrize("mode", list(SplitMode))
def test_corrected_cue_split_can_be_reopened_without_double_processing(
    tmp_path: Path, mode: SplitMode
) -> None:
    audio = pcm(5880)
    source = tmp_path / "album.flac"
    encode(source, OutputPreset(), audio)
    cue = tmp_path / "album.cue"
    cue.write_text(
        'FILE "album.flac" WAVE\n TRACK 01 AUDIO\n FLAGS PRE\n'
        " INDEX 01 00:00:00\n TRACK 02 AUDIO\n INDEX 01 00:00:05\n"
    )
    cancel = CancellationToken()
    options = SplitOptions(mode, encodings=(replace(OutputPreset(), deemphasis=True),))
    plan = prepare_split(cue, tmp_path, options, cancel)
    queue = EncodingQueue()
    try:
        result = run_split(plan, cancel, queue=queue)
        assert result.status == "Completed", result.error
        assert result.cue_sheets
        reopened = prepare_split(result.cue_sheets[0], tmp_path, options, cancel)
        assert all(
            r.status != Emphasis.PRESENT
            for m in reopened.encoding.metadata
            for r in m.emphasis
        )
        second = run_split(reopened, cancel, queue=queue)
        assert second.status == "Completed", second.error
        first_tasks = queue.snapshots(result.encoding_tasks)
        next_tasks = queue.snapshots(second.encoding_tasks)
        assert [decode(t.request.destination) for t in first_tasks] == [
            decode(t.request.destination) for t in next_tasks
        ]
    finally:
        queue.close()
