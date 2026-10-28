"""File jobs survive crashes and never claim ownership of original audio."""

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from encoding.helpers import pcm
from splitting.test_split import read_audio, write_audio

from openaudiocopy.application.conversion.job import run_conversion
from openaudiocopy.application.conversion.model import WAVE_OUTPUT, ConversionOptions
from openaudiocopy.application.conversion.prepare import prepare_conversion
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue

from .test_conversion import tagged_flac


def interrupt(root: Path, stage: str, codec: str = "flac") -> Path:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.conversion.restart_child",
            str(root),
            stage,
            codec,
        ],
        timeout=30,
    )
    assert result.returncode == 71
    return Path((root / "result-directory.txt").read_text())


@pytest.mark.parametrize(
    "stage", ["queued", "decoding", "prepared", "linked", "completed", "state"]
)
@pytest.mark.parametrize("codec", ["flac", "wav"])
def test_resume_conversion_after_process_termination(
    tmp_path: Path, stage: str, codec: str
) -> None:
    source = tmp_path / "original.flac"
    tags = tagged_flac(source)
    original = source.read_bytes(), source.stat().st_mtime_ns
    directory = interrupt(tmp_path, stage, codec)
    queue = EncodingQueue(database=tmp_path / "queue.sqlite3")
    try:
        (task,) = queue.snapshots()
        assert task.status == EncodingStatus.INTERRUPTED
        assert task.request.tags == tags
        assert queue.interrupted_batches() == ()
        assert queue.store.sources() == ()
        queue.retry(task.identifier)
        (finished,) = queue.wait((task.identifier,), CancellationToken())
        assert finished.status == EncodingStatus.COMPLETE, finished.error
        assert not finished.error
        output = task.request.destination
        assert read_audio(output) == pcm()
        if codec == "flac":
            metadata = read_metadata(output)
            assert metadata.tags == tags.values
            assert len(metadata.artwork) == 2
        else:
            assert (
                "Metadata tags will not be retained"
                in (directory / "conversion.log").read_text()
            )
        assert not list(directory.rglob(".encode-*"))
        assert not list(directory.rglob("*.pcm"))
        assert (source.read_bytes(), source.stat().st_mtime_ns) == original
        assert not (tmp_path / "encoding.json").exists()
    finally:
        queue.close()


@pytest.mark.parametrize("stage", ["queued", "prepared"])
@pytest.mark.parametrize("mutation", ["missing", "replaced", "edited"])
def test_changed_original_refuses_resume_and_restoration_recovers(
    tmp_path: Path, stage: str, mutation: str
) -> None:
    source = tmp_path / "original.flac"
    tagged_flac(source)
    data, stat = source.read_bytes(), source.stat()
    directory = interrupt(tmp_path, stage)
    if mutation == "edited":
        source.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    else:
        source.rename(tmp_path / "saved.flac")
        if mutation == "replaced":
            source.write_bytes(data)
            os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    queue = EncodingQueue(database=tmp_path / "queue.sqlite3")
    try:
        (task,) = queue.snapshots()
        queue.retry(task.identifier)
        (failed,) = queue.wait((task.identifier,), CancellationToken())
        assert failed.status in (EncodingStatus.FAILED, EncodingStatus.UNAVAILABLE)
        assert not task.request.destination.exists()
        if mutation == "edited":
            source.write_bytes(data)
            os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        else:
            (tmp_path / "saved.flac").replace(source)
        queue.retry(task.identifier)
        (finished,) = queue.wait((task.identifier,), CancellationToken())
        assert finished.status == EncodingStatus.COMPLETE, finished.error
        assert read_audio(task.request.destination) == pcm()
        assert source.read_bytes() == data
        assert not list(directory.rglob("*.pcm"))
    finally:
        queue.close()


def test_output_collision_is_preserved_then_resumable(tmp_path: Path) -> None:
    source = tmp_path / "original.flac"
    tagged_flac(source)
    interrupt(tmp_path, "prepared")
    queue = EncodingQueue(database=tmp_path / "queue.sqlite3")
    try:
        (task,) = queue.snapshots()
        output = task.request.destination
        output.write_bytes(b"User file")
        queue.retry(task.identifier)
        assert (
            queue.wait((task.identifier,), CancellationToken())[0].status
            == EncodingStatus.FAILED
        )
        assert output.read_bytes() == b"User file"
        output.unlink()
        queue.retry(task.identifier)
        assert (
            queue.wait((task.identifier,), CancellationToken())[0].status
            == EncodingStatus.COMPLETE
        )
        assert read_audio(output) == pcm()
    finally:
        queue.close()


@pytest.mark.parametrize("decompress", [False, True])
def test_cancel_during_decode_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decompress: bool
) -> None:
    source = tmp_path / "original.wav"
    write_audio(source, pcm(40000))
    options = ConversionOptions((WAVE_OUTPUT,)) if decompress else ConversionOptions()
    plan = prepare_conversion((source,), tmp_path, options, CancellationToken())
    original = source.read_bytes()
    token = CancellationToken()
    stream = FileSource.stream

    def interrupted(
        self: FileSource,
        ranges: tuple[SampleRange, ...],
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None:
        def block(data: bytes) -> None:
            consume(data)
            token.cancel()
            cancel.cancel()

        stream(self, ranges, cancel, block)

    queue = EncodingQueue(database=tmp_path / "queue.sqlite3")
    try:
        with monkeypatch.context() as patch:
            patch.setattr(FileSource, "stream", interrupted)
            result = run_conversion(plan, queue, token)
        assert result.status == "Cancelled"
        (task,) = queue.snapshots()
        assert task.status == EncodingStatus.CANCELLED
        assert not task.request.destination.exists()
        assert not list(plan.directory.rglob("*.pcm"))
        queue.retry(task.identifier)
        (finished,) = queue.wait((task.identifier,), CancellationToken())
        assert finished.status == EncodingStatus.COMPLETE, finished.error
        assert read_audio(task.request.destination) == pcm(40000)
        assert source.read_bytes() == original
        queue.discard(task.identifier)
        assert source.read_bytes() == original
    finally:
        queue.close()


def test_discard_interrupted_conversion_keeps_original_and_other_files(
    tmp_path: Path,
) -> None:
    source = tmp_path / "original.flac"
    tagged_flac(source)
    original = source.read_bytes()
    directory = interrupt(tmp_path, "prepared")
    sentinel = directory / "notes.txt"
    sentinel.write_text("Leave me")
    queue = EncodingQueue(database=tmp_path / "queue.sqlite3")
    try:
        queue.discard(queue.snapshots()[0].identifier)
        assert not queue.snapshots()
        assert source.read_bytes() == original
        assert sentinel.read_text() == "Leave me"
        assert not list(directory.rglob(".encode-*"))
    finally:
        queue.close()
