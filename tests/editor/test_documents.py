import gc
import math
import random
import struct
import sys
import wave
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from support.editor import MemoryAudio, apply, region

from openaudiocopy.application.editor import files as editor_files
from openaudiocopy.application.editor.document import AudioDocument
from openaudiocopy.application.editor.files import open_document, save_audio
from openaudiocopy.application.editor.storage import PcmStorage
from openaudiocopy.audiofiles.metadata import FileMetadata
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.editor.audio import AudioSnapshot
from openaudiocopy.core.editor.effects import (
    DC,
    ChannelMode,
    Channels,
    Equalizer,
    Fade,
    Gain,
    GlitchRepair,
    Interpolate,
    Normalize,
    Reverse,
)
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.spectral import (
    SpectralSettings,
    analyze_overview,
    analyze_peaks,
)
from openaudiocopy.encoding.process import EncoderError
from openaudiocopy.outputs.replacement import RollbackError


def audio(values: list[int]) -> bytes:
    return b"".join(struct.pack("<hh", n, -n) for n in values)


def document(tmp_path: Path, values: list[int]) -> AudioDocument:
    store = PcmStorage(tmp_path)
    snapshot = store.append((audio(values),), len(values), CancellationToken())
    return AudioDocument(store, snapshot, FileMetadata(AudioTags()))


def read(snapshot: AudioSnapshot) -> bytes:
    return snapshot.read(0, snapshot.frames, CancellationToken())


def test_splices_and_history_keep_exact_audio(tmp_path: Path) -> None:
    doc = document(tmp_path, list(range(30)))
    original = doc.snapshot
    clip = original.slice(8, 7)
    doc.splice(region(3, 8), clip, "Paste")
    assert read(doc.snapshot) == audio(
        list(range(3)) + list(range(8, 15)) + list(range(8, 30))
    )
    assert doc.modified
    doc.silence(region(0, 2), 4)
    assert read(doc.snapshot).startswith(bytes(16) + audio([2]))
    doc.undo()
    doc.undo()
    assert doc.snapshot is original
    assert not doc.modified
    doc.redo()
    assert doc.snapshot.frames == 32
    doc.splice(region(0, 32), AudioSnapshot(()), "Delete")
    assert doc.snapshot.frames == 0
    assert not doc.redo_label
    doc.undo()
    assert doc.snapshot.frames == 32


def test_clipboard_keeps_source_after_document_closes(tmp_path: Path) -> None:
    first = document(tmp_path, [10, 20, 30, 40])
    path = first.storage.path
    clip = first.snapshot.slice(1, 2)
    del first
    gc.collect()
    assert path.exists()
    second = document(tmp_path, [1, 2])
    second.splice(region(1, 1), clip, "Paste")
    del clip
    gc.collect()
    assert read(second.snapshot) == audio([1, 20, 30, 2])
    del second
    gc.collect()
    assert not path.exists()


def test_cancelled_or_short_edit_never_changes_document(tmp_path: Path) -> None:
    doc = document(tmp_path, [1, 2, 3])
    token = CancellationToken()
    old_size = doc.storage.path.stat().st_size

    def interrupted() -> Iterator[bytes]:
        yield audio([99])
        token.cancel()
        yield audio([100])

    with pytest.raises(JobCancelled):
        doc.prepare(region(0, 2), interrupted(), 2, "Change", token)
    with pytest.raises(ValueError, match="complete audio"):
        doc.prepare(region(0, 2), (audio([99]),), 2, "Change", CancellationToken())
    assert read(doc.snapshot) == audio([1, 2, 3])
    assert doc.storage.path.stat().st_size == old_size
    assert not doc.modified


def test_stale_preview_cannot_replace_newer_edit(tmp_path: Path) -> None:
    doc = document(tmp_path, [1, 2, 3])
    preview = doc.prepare(region(0, 1), (audio([50]),), 1, "Gain", CancellationToken())
    assert read(doc.snapshot) == audio([1, 2, 3])
    doc.silence(region(1, 2), 1)
    with pytest.raises(ValueError, match="changed"):
        doc.commit(preview)
    assert read(preview.before) == audio([1, 2, 3])
    assert read(preview.after) == audio([50, 2, 3])


def test_storage_limit_is_checked_before_processing(tmp_path: Path) -> None:
    store = PcmStorage(tmp_path, maximum_bytes=8)
    store.append((audio([1, 2]),), 2, CancellationToken())
    with pytest.raises(ValueError, match="storage limit"):
        store.append((audio([3]),), 1, CancellationToken())
    assert store.frames == 2


def test_working_folder_is_created_when_configured_cache_is_missing(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "cache" / "editor"
    assert not directory.exists()
    store = PcmStorage(directory)
    snapshot = store.append((audio([1, 2]),), 2, CancellationToken())
    assert directory.is_dir()
    assert read(snapshot) == audio([1, 2])


def test_working_folder_error_identifies_temporary_storage(tmp_path: Path) -> None:
    invalid = tmp_path / "file"
    invalid.write_bytes(b"Keep this file")
    with pytest.raises(OSError, match="editor's working folder"):
        PcmStorage(invalid / "editor")
    assert invalid.read_bytes() == b"Keep this file"


def test_save_validates_pcm_and_detects_changed_original(tmp_path: Path) -> None:
    path = tmp_path / "original.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        stream.writeframes(audio([1, 2, 3, 4]))
    doc = open_document(path, CancellationToken(), working_directory=tmp_path)
    doc.silence(region(1, 3), 2)
    saved = save_audio(
        doc.snapshot, doc.metadata.tags, path, doc.source_sha256, CancellationToken()
    )
    doc.saved(doc.snapshot, saved.path, saved.sha256)
    assert not doc.modified
    with wave.open(str(path), "rb") as stream:
        assert stream.readframes(4) == audio([1, 0, 0, 4])
    assert saved.validation.decoded.frames == 4
    path.write_bytes(b"replaced by another program")
    with pytest.raises(ValueError, match="changed"):
        save_audio(
            doc.snapshot, doc.metadata.tags, path, saved.sha256, CancellationToken()
        )
    assert path.read_bytes() == b"replaced by another program"
    assert not list(tmp_path.glob(".oac-save-*"))


def test_flac_save_retains_repeated_tags(tmp_path: Path) -> None:
    doc = document(tmp_path, list(range(200)))
    tags = AudioTags((("ARTIST", "One"), ("ARTIST", "Two"), ("GENRE", "Jazz")))
    path = tmp_path / "saved.flac"
    save_audio(doc.snapshot, tags, path, None, CancellationToken())
    loaded = open_document(path, CancellationToken(), working_directory=tmp_path)
    assert read(loaded.snapshot) == read(doc.snapshot)
    assert loaded.metadata.tags == tags


@pytest.mark.parametrize(
    "failure",
    (
        ValueError("Publication failed"),
        JobCancelled(),
        RollbackError("Rollback failed"),
    ),
)
def test_save_preserves_publication_error_and_rollback_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    doc = document(tmp_path, [1, 2, 3, 4])
    destination = tmp_path / "saved.wav"
    cleanup_calls: list[Path] = []

    def publish(*_args: object) -> None:
        raise failure

    def cleanup(path: Path) -> None:
        cleanup_calls.append(path)
        raise PermissionError("Cleanup failed")

    monkeypatch.setattr(editor_files, "replace_outputs", publish)
    monkeypatch.setattr(editor_files, "shutil", SimpleNamespace(rmtree=cleanup))
    with pytest.raises(type(failure)) as caught:
        save_audio(
            doc.snapshot, doc.metadata.tags, destination, None, CancellationToken()
        )

    assert caught.value is failure
    assert not destination.exists()
    if isinstance(failure, RollbackError):
        assert not cleanup_calls
    else:
        assert len(cleanup_calls) == 1
        assert "Could not remove temporary folder" in caught.value.__notes__[0]
    assert len(list(tmp_path.glob(".oac-save-*/working.pcm"))) == 1


def _wave(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), "wb") as stream:
        stream.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        stream.writeframes(pcm)


def test_random_splices_and_undo_match_a_literal_frame_list(tmp_path: Path) -> None:
    rng = random.Random(83017)
    original = [(n, -n) for n in range(128)]
    source = MemoryAudio(original)
    storage = PcmStorage(tmp_path)
    snapshot = storage.append((source.pcm,), source.frames, CancellationToken())
    document = AudioDocument(storage, snapshot, FileMetadata(AudioTags()))
    history = [original]
    for _ in range(80):
        current = history[-1]
        start = rng.randrange(len(current) + 1)
        end = rng.randrange(start, len(current) + 1)
        clip_start = rng.randrange(len(current) + 1)
        clip_end = rng.randrange(clip_start, len(current) + 1)
        clip = document.snapshot.slice(clip_start, clip_end - clip_start)
        document.splice(region(start, end), clip, "Paste")
        expected = current[:start] + current[clip_start:clip_end] + current[end:]
        history.append(expected)
        assert document.snapshot.read(
            0, len(expected), CancellationToken()
        ) == b"".join(struct.pack("<hh", *frame) for frame in expected)
    for expected in reversed(history[:-1]):
        document.undo()
        assert document.snapshot.read(
            0, len(expected), CancellationToken()
        ) == b"".join(struct.pack("<hh", *frame) for frame in expected)
    assert document.snapshot is snapshot
    assert not document.modified


@pytest.mark.parametrize("channels", (1, 2, 3))
def test_effects_do_not_depend_on_chunk_boundaries(channels: int) -> None:
    rng = random.Random(5139)
    source = MemoryAudio(
        [
            (rng.randrange(-32768, 32768), rng.randrange(-32768, 32768))
            for _ in range(5007)
        ]
    )
    effects = (
        Gain(4.25, channels),
        Fade(1.1, 0.0, True, channels),
        Normalize(-3.0, channels),
        DC(channels=channels),
        Reverse(channels),
        Channels(ChannelMode.MONO, channels),
        Interpolate(channels),
        GlitchRepair(1000, channels),
        Equalizer((3, -1, 2, -3, 1, -2, 4, -4), -0.3, channels),
    )
    for effect in effects:
        expected = apply(source, effect, 127, 4993, chunk=65536)
        for chunk in (1, 127, 2049):
            actual = apply(source, effect, 127, 4993, chunk=chunk)
            assert actual == expected, (effect, chunk)
        if channels != 3:
            untouched = 1 if channels == 1 else 0
            before = list(struct.iter_unpack("<hh", source.pcm))[127:4993]
            after = list(struct.iter_unpack("<hh", expected))
            assert [frame[untouched] for frame in after] == [
                frame[untouched] for frame in before
            ]


@pytest.mark.parametrize("suffix", (".wav", ".flac"))
@pytest.mark.parametrize(
    "stage", ("Preparing audio", "Encoding", "Checking decoded PCM")
)
def test_cancelled_save_leaves_original_and_document_unchanged(
    tmp_path: Path, suffix: str, stage: str
) -> None:
    source = MemoryAudio([(n % 15000, -(n % 15000)) for n in range(33000)])
    storage = PcmStorage(tmp_path)
    snapshot = storage.append((source.pcm,), source.frames, CancellationToken())
    destination = tmp_path / ("audio" + suffix)
    first = save_audio(snapshot, AudioTags(), destination, None, CancellationToken())
    original_file = destination.read_bytes()
    token = CancellationToken()
    visited = []

    def progress(name: str, done: int, total: int) -> None:
        visited.append(name)
        if name == stage:
            token.cancel()

    with pytest.raises(JobCancelled):
        save_audio(snapshot, AudioTags(), destination, first.sha256, token, progress)
    assert stage in visited
    assert destination.read_bytes() == original_file
    assert snapshot.read(0, snapshot.frames, CancellationToken()) == source.pcm
    assert not list(tmp_path.glob(".oac-save-*"))


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows does not let another program replace a file that is open",
)
def test_source_replacement_during_open_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "input.wav"
    pcm = MemoryAudio([(n, -n) for n in range(17000)]).pcm
    _wave(source, pcm)
    changed = False

    def progress(_name: str, _done: int, _total: int) -> None:
        nonlocal changed
        if not changed:
            changed = True
            replacement = tmp_path / "replacement.wav"
            _wave(replacement, bytes(len(pcm)))
            replacement.replace(source)

    with pytest.raises(ValueError, match="changed"):
        open_document(source, CancellationToken(), progress, working_directory=tmp_path)


@pytest.mark.parametrize("extra", (1, 2, 3))
@pytest.mark.parametrize("physical", (False, True))
def test_open_rejects_partial_stereo_frame_tails(
    tmp_path: Path, extra: int, physical: bool
) -> None:
    path = tmp_path / "malformed.wav"
    pcm = MemoryAudio([(123, -456)] * 100).pcm
    _wave(path, pcm)
    contents = bytearray(path.read_bytes())
    struct.pack_into("<I", contents, 4, len(contents) - 8 + extra)
    struct.pack_into("<I", contents, 40, len(pcm) + extra)
    if physical:
        contents.extend(bytes(extra))
    path.write_bytes(contents)

    with pytest.raises(ValueError):
        open_document(path, CancellationToken(), working_directory=tmp_path)
    assert path.read_bytes() == contents


def test_open_rejects_a_truncated_flac_audio_frame(tmp_path: Path) -> None:
    source = MemoryAudio([(n % 15000, -(n % 15000)) for n in range(33000)])
    storage = PcmStorage(tmp_path)
    snapshot = storage.append((source.pcm,), source.frames, CancellationToken())
    destination = tmp_path / "truncated.flac"
    save_audio(snapshot, AudioTags(), destination, None, CancellationToken())
    damaged = destination.read_bytes()[:-16]
    destination.write_bytes(damaged)

    with pytest.raises((ValueError, EncoderError)):
        open_document(destination, CancellationToken(), working_directory=tmp_path)
    assert destination.read_bytes() == damaged


def test_supported_spectral_hop_does_not_omit_end_audio() -> None:
    samples = [(0, 0)] * 192 + [
        (round(20000 * math.sin(2 * math.pi * n / 16)), 0) for n in range(64)
    ]
    source = MemoryAudio(samples)
    with pytest.raises(ValueError, match="overlap"):
        SpectralSettings(window_frames=256, hop_frames=256)
    settings = SpectralSettings(window_frames=256, hop_frames=128)
    overview = analyze_overview(
        source, settings, 0, source.frames, 16, CancellationToken()
    )
    peaks = analyze_peaks(source, 0, source.frames, 1, CancellationToken())
    assert peaks.left == ((-20000, 20000),)
    assert (
        max(
            overview.value(0, column, frequency)
            for column in range(overview.columns)
            for frequency in range(overview.bins)
        )
        > -100
    )
