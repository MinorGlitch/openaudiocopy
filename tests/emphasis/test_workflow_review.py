import base64
import hashlib
import json
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from audio_codecs.helpers import decode, encode, pcm

from openaudiocopy.application.conversion.job import run_conversion
from openaudiocopy.application.conversion.model import WAVE_OUTPUT, ConversionOptions
from openaudiocopy.application.conversion.prepare import prepare_conversion
from openaudiocopy.application.editor.files import open_document, save_audio
from openaudiocopy.application.loudness import scanning
from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.model import SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.audiofiles.loudness import scan_file
from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.editor.effects import Reverse, render_effect
from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.core.loudness.scanner import LoudnessScanner
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset, WaveSettings
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.emphasis import DeemphasisFilter, EmphasisProcessor
from openaudiocopy.core.pcm.emphasis_tags import with_emphasis
from openaudiocopy.core.playback.emphasis import stream_audible
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue


@pytest.mark.parametrize(
    "declaration",
    [
        'REM PRE_EMPHASIS "0"',
        'REM PRE_EMPHASIS "0"\n REM DEEMPHASIS "50/15us"',
    ],
)
@pytest.mark.parametrize("album_level", [False, True])
def test_explicit_cue_disagreement_prevents_corrected_split(
    tmp_path: Path, declaration: str, album_level: bool
) -> None:
    source = tmp_path / "album.flac"
    audio = pcm(5880)
    encode(source, OutputPreset(), audio, AudioTags((("PRE_EMPHASIS", "1"),)))
    cue = tmp_path / "album.cue"
    header = 'FILE "album.flac" WAVE\n TRACK 01 AUDIO\n'
    if album_level:
        text = declaration + "\n" + header
    else:
        text = header + " " + declaration + "\n"
    cue.write_text(text + " INDEX 01 00:00:00\n")

    cancel = CancellationToken()
    plan = prepare_split(
        cue,
        tmp_path,
        SplitOptions(
            SplitMode.WITH_GAPS,
            encodings=(OutputPreset(deemphasis=True),),
        ),
        cancel,
    )
    result = run_split(plan, cancel)

    assert result.status == "Failed", result.error
    assert "Resolve pre-emphasis" in result.error
    assert not result.outputs
    assert decode(source) == audio


@pytest.mark.parametrize(
    "encodings",
    [(), (WAVE_OUTPUT,), (OutputPreset(settings=WaveSettings()),)],
)
def test_mixed_emphasis_refuses_wave_and_companion_cue_split(
    tmp_path: Path, encodings: tuple[OutputPreset, ...]
) -> None:
    source = tmp_path / "album.flac"
    audio = pcm(5880)
    regions = (
        EmphasisRegion(0, 2940, Emphasis.PRESENT),
        EmphasisRegion(2940, 5880, Emphasis.ABSENT),
    )
    encode(source, OutputPreset(), audio, with_emphasis(AudioTags(), regions))
    cue = tmp_path / "album.cue"
    cue.write_text('FILE "album.flac" WAVE\n TRACK 01 AUDIO\n INDEX 01 00:00:00\n')
    cancel = CancellationToken()
    options = SplitOptions(SplitMode.WITH_GAPS, encodings=encodings)
    with pytest.raises(ValueError, match="Pre-emphasis changes inside a CUE track"):
        prepare_split(cue, tmp_path, options, cancel)


def test_album_cue_correction_record_prevents_filtering_an_untagged_file(
    tmp_path: Path,
) -> None:
    source = tmp_path / "album.wav"
    audio = DeemphasisFilter().process(pcm(5880))
    encode(source, WAVE_OUTPUT, audio)
    cue = tmp_path / "album.cue"
    cue.write_text(
        'REM DEEMPHASIS "50/15us"\n'
        'FILE "album.wav" WAVE\n TRACK 01 AUDIO\n INDEX 01 00:00:00\n'
    )
    cancel = CancellationToken()
    options = SplitOptions(
        SplitMode.WITH_GAPS, encodings=(OutputPreset(deemphasis=True),)
    )
    plan = prepare_split(cue, tmp_path, options, cancel)
    assert plan.encoding.metadata[0].emphasis == (
        EmphasisRegion(0, 5880, Emphasis.CORRECTED),
    )

    result = run_split(plan, cancel)
    assert result.status == "Completed", result.error
    assert decode(result.outputs[0].path) == audio
    assert result.outputs[0].validation is not None
    assert not result.outputs[0].validation.deemphasis_applied
    reopened = prepare_split(result.cue_sheets[0], tmp_path, options, cancel)
    assert reopened.encoding.metadata[0].emphasis == plan.encoding.metadata[0].emphasis


def test_raw_and_corrected_lossless_outputs_measure_the_same_audible_gain(
    tmp_path: Path,
) -> None:
    source = tmp_path / "album.flac"
    audio = pcm(44100)
    encode(source, OutputPreset(), audio, AudioTags((("PRE_EMPHASIS", "1"),)))
    cancel = CancellationToken()
    plan = prepare_conversion(
        (source,),
        tmp_path,
        ConversionOptions(
            (
                OutputPreset(identifier="raw", replay_gain=GainMode.TRACK),
                OutputPreset(
                    identifier="corrected",
                    replay_gain=GainMode.TRACK,
                    deemphasis=True,
                ),
            )
        ),
        cancel,
    )
    queue = EncodingQueue()
    try:
        result = run_conversion(plan, queue, cancel)
        assert result.status == "Completed", result.error
        raw = next(t for t in result.tasks if t.request.preset.identifier == "raw")
        corrected = next(
            t for t in result.tasks if t.request.preset.identifier == "corrected"
        )
        assert decode(raw.request.destination) == audio
        assert decode(corrected.request.destination) == DeemphasisFilter().process(
            audio
        )
        assert raw.loudness is not None and corrected.loudness is not None
        assert raw.loudness.track == corrected.loudness.track
        for task in (raw, corrected):
            queue.publications.validate_task(task, cancel)
            tags = dict(read_file_metadata(task.request.destination).tags.values)
            assert "REPLAYGAIN_TRACK_GAIN" in tags
    finally:
        queue.close()


def test_complete_loudness_scan_matches_playback_across_all_emphasis_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "mixed.flac"
    audio = pcm(60000)
    regions = (
        EmphasisRegion(0, 10000, Emphasis.PRESENT),
        EmphasisRegion(10000, 20000, Emphasis.UNKNOWN),
        EmphasisRegion(20000, 30000, Emphasis.PRESENT),
        EmphasisRegion(30000, 40000, Emphasis.CONFLICT),
        EmphasisRegion(40000, 50000, Emphasis.CORRECTED),
        EmphasisRegion(50000, 60000, Emphasis.ABSENT),
    )
    encode(path, OutputPreset(), audio, with_emphasis(AudioTags(), regions))
    cancel = CancellationToken()
    source = FileSource.inspect(path)
    whole = (SampleRange(SampleFramePosition(0), SampleFramePosition(source.frames)),)
    audible = LoudnessScanner()
    stream_audible(source, whole, regions, cancel, audible.update)

    calls = []
    stream = FileSource.stream

    def checked_stream(
        source: FileSource,
        ranges: tuple[SampleRange, ...],
        token: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None:
        calls.append(ranges)
        stream(source, ranges, token, consume)

    monkeypatch.setattr(FileSource, "stream", checked_stream)
    measured = scan_file(path, cancel)
    assert calls == [whole]
    assert measured.measurement == audible.result()
    with pytest.raises(ValueError, match="Resolve pre-emphasis"):
        prepare_conversion(
            (path,),
            tmp_path,
            ConversionOptions((OutputPreset(deemphasis=True),)),
            cancel,
        )


@pytest.mark.parametrize(
    "markers",
    [
        {},
        {"complete_stream": True},
        {"deemphasis": "50/15us"},
        {"complete_stream": False, "deemphasis": "50/15us"},
        {"complete_stream": 1, "deemphasis": "50/15us"},
        {"complete_stream": True, "deemphasis": "none"},
    ],
)
def test_legacy_loudness_cache_is_replaced_then_reused_only_with_current_markers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    markers: dict[str, object],
) -> None:
    path = tmp_path / "mixed.flac"
    regions = (
        EmphasisRegion(0, 30000, Emphasis.PRESENT),
        EmphasisRegion(30000, 60000, Emphasis.ABSENT),
    )
    encode(path, OutputPreset(), pcm(60000), with_emphasis(AudioTags(), regions))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    cache = tmp_path / "scans.sqlite"
    with sqlite3.connect(cache) as connection:
        connection.execute(
            "CREATE TABLE replaygain2 "
            "(sha256 TEXT PRIMARY KEY, measurement TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO replaygain2 VALUES (?, ?)",
            (
                digest,
                json.dumps(
                    {
                        **markers,
                        "frames": 60000,
                        "peak": 0,
                        "energies": base64.b64encode(b"").decode("ascii"),
                    }
                ),
            ),
        )

    calls = []
    original_scan = scanning.scan_file

    def counted_scan(
        path: Path,
        cancel: CancellationToken,
        progress: scanning.Progress,
    ) -> scanning.ScannedFile:
        calls.append(path)
        return original_scan(path, cancel, progress)

    monkeypatch.setattr(scanning, "scan_file", counted_scan)
    first = scanning.scan_files(
        (path,), CancellationToken(), album=True, cache_path=cache
    )
    second = scanning.scan_files(
        (path,), CancellationToken(), album=True, cache_path=cache
    )
    assert calls == [path]
    assert first == second
    assert first.files[0].measurement.peak > 0
    with sqlite3.connect(cache) as connection:
        (document,) = connection.execute(
            "SELECT measurement FROM replaygain2 WHERE sha256=?", (digest,)
        ).fetchone()
    saved = json.loads(document)
    assert saved["complete_stream"] is True
    assert saved["deemphasis"] == "50/15us"


def test_reversing_editor_audio_moves_emphasis_with_its_samples(tmp_path: Path) -> None:
    source = tmp_path / "album.flac"
    audio = pcm(5880)
    regions = (
        EmphasisRegion(0, 2940, Emphasis.PRESENT),
        EmphasisRegion(2940, 5880, Emphasis.ABSENT),
    )
    encode(source, OutputPreset(), audio, with_emphasis(AudioTags(), regions))
    cancel = CancellationToken()
    document = open_document(source, cancel, working_directory=tmp_path)
    region = SampleRange(SampleFramePosition(0), SampleFramePosition(5880))
    original = document.snapshot
    edit = document.prepare(
        region,
        render_effect(original, region, Reverse(), cancel),
        region.frames,
        "Reverse",
        cancel,
        effect=Reverse(),
    )
    document.commit(edit)

    expected = b"".join(audio[i : i + 4] for i in range(len(audio) - 4, -1, -4))
    assert document.snapshot.read(0, 5880, cancel) == expected
    assert document.snapshot.emphasis == (
        EmphasisRegion(0, 2940, Emphasis.ABSENT),
        EmphasisRegion(2940, 5880, Emphasis.PRESENT),
    )
    document.undo()
    assert document.snapshot == original


@pytest.mark.parametrize("channels", [1, 2, 3])
def test_partial_editor_reversal_preserves_surrounding_emphasis(
    tmp_path: Path, channels: int
) -> None:
    source = tmp_path / "album.flac"
    audio = pcm(5880)
    regions = (
        EmphasisRegion(0, 2940, Emphasis.PRESENT),
        EmphasisRegion(2940, 5880, Emphasis.ABSENT),
    )
    encode(source, OutputPreset(), audio, with_emphasis(AudioTags(), regions))
    cancel = CancellationToken()
    document = open_document(source, cancel, working_directory=tmp_path)
    selection = SampleRange(SampleFramePosition(1470), SampleFramePosition(4410))
    original = document.snapshot
    effect = Reverse(channels=channels)
    blocks = render_effect(original, selection, effect, cancel)

    if channels != 3:
        size = document.storage.path.stat().st_size
        with pytest.raises(ValueError, match="pre-emphasis at different positions"):
            document.prepare(
                selection,
                blocks,
                selection.frames,
                "Reverse",
                cancel,
                effect=effect,
            )
        assert document.snapshot is original
        assert not document.modified
        assert document.storage.path.stat().st_size == size
        return

    document.commit(
        document.prepare(
            selection,
            blocks,
            selection.frames,
            "Reverse",
            cancel,
            effect=effect,
        )
    )
    expected = (
        EmphasisRegion(0, 1470, Emphasis.PRESENT),
        EmphasisRegion(1470, 2940, Emphasis.ABSENT),
        EmphasisRegion(2940, 4410, Emphasis.PRESENT),
        EmphasisRegion(4410, 5880, Emphasis.ABSENT),
    )
    assert document.snapshot.emphasis == expected
    saved = save_audio(
        document.snapshot,
        document.metadata.tags,
        tmp_path / "reversed.flac",
        None,
        cancel,
    )
    assert FileSource.inspect(saved.path).emphasis_regions(cancel) == expected
    assert decode(saved.path, 0, 1470) == audio[: 1470 * 4]
    assert decode(saved.path, 4410) == audio[4410 * 4 :]


def test_cancelled_correction_restarts_from_original_pcm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "album.flac"
    audio = pcm(44100)
    encode(source, OutputPreset(), audio, AudioTags((("PRE_EMPHASIS", "1"),)))
    cancel = CancellationToken()
    plan = prepare_conversion(
        (source,),
        tmp_path,
        ConversionOptions((OutputPreset(deemphasis=True),)),
        cancel,
    )
    request = replace(plan.requests[0], batch_id=None)
    database = tmp_path / "queue.sqlite"
    queue = EncodingQueue(database=database)
    process = EmphasisProcessor.process

    def interrupt(processor: EmphasisProcessor, block: bytes) -> bytes:
        output = process(processor, block)
        processor.cancel.cancel()
        return output

    try:
        with monkeypatch.context() as patch:
            patch.setattr(EmphasisProcessor, "process", interrupt)
            identifiers = queue.submit((request,), cancel)
            (stopped,) = queue.wait(identifiers, cancel)
            assert stopped.status == EncodingStatus.CANCELLED, stopped.error
            assert not stopped.request.destination.exists()
            assert decode(source) == audio
            assert not list(stopped.request.destination.parent.glob(".encode-*"))
    finally:
        queue.close()

    queue = EncodingQueue(database=database)
    try:
        (saved,) = queue.snapshots(identifiers)
        assert saved.request.preset.deemphasis
        assert saved.request.emphasis == (EmphasisRegion(0, 44100, Emphasis.PRESENT),)
        queue.retry(saved.identifier)
        (finished,) = queue.wait(identifiers, cancel)
        assert finished.status == EncodingStatus.COMPLETE, finished.error
        assert finished.validation is not None
        assert finished.validation.deemphasis_applied
        assert decode(finished.request.destination) == DeemphasisFilter().process(audio)
        assert FileSource.inspect(finished.request.destination).emphasis_regions(
            cancel
        ) == (EmphasisRegion(0, 44100, Emphasis.CORRECTED),)
        queue.publications.validate_task(finished, cancel)
    finally:
        queue.close()
