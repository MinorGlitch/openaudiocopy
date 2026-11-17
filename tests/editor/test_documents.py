import gc
import struct
import wave
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from openaudiocopy.application.editor import files as editor_files
from openaudiocopy.application.editor.document import AudioDocument
from openaudiocopy.application.editor.files import open_document, save_audio
from openaudiocopy.application.editor.storage import PcmStorage
from openaudiocopy.audiofiles.metadata import FileMetadata
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.editor.audio import AudioSnapshot
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.outputs.replacement import RollbackError


def region(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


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
