"""Independent conversion checks for file ownership and whole-batch recovery."""

import os
import struct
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
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.encoding.adapter import EncoderIdentity
from openaudiocopy.encoding.flac import FlacAdapter
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.encoding.wave import WaveAdapter


def test_hardlinked_inputs_are_rejected_before_queue_admission(tmp_path: Path) -> None:
    source = tmp_path / "first.wav"
    alias = tmp_path / "second.wav"
    write_audio(source, pcm())
    os.link(source, alias)
    with pytest.raises(ValueError, match="same input file"):
        prepare_conversion(
            (source, alias), tmp_path, ConversionOptions(), CancellationToken()
        )
    assert not list(tmp_path.glob("Converted audio-*"))
    assert read_audio(source) == read_audio(alias) == pcm()


@pytest.mark.parametrize("preset", [OutputPreset(), WAVE_OUTPUT])
def test_changed_input_after_encoding_is_not_published_or_owned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, preset: OutputPreset
) -> None:
    original = tmp_path / "original.wav"
    write_audio(original, pcm())
    before = original.read_bytes()
    stat = original.stat()
    plan = prepare_conversion(
        (original,), tmp_path, ConversionOptions((preset,)), CancellationToken()
    )
    adapter = FlacAdapter if preset.codec == "flac" else WaveAdapter
    encode = adapter.encode

    def altered(
        source: Path,
        destination: Path,
        expected: PcmDigest,
        tags: EncoderMetadata,
        preset: OutputPreset,
        identity: EncoderIdentity,
        cancel: CancellationToken,
        progress: Callable[[str, int], None],
    ) -> None:
        encode(source, destination, expected, tags, preset, identity, cancel, progress)
        original.write_bytes(before[:-1] + bytes([before[-1] ^ 1]))
        os.utime(original, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    monkeypatch.setattr(adapter, "encode", staticmethod(altered))
    queue = EncodingQueue(database=tmp_path / "queue.sqlite3")
    try:
        result = run_conversion(plan, queue, CancellationToken())
        assert result.status == "Failed"
        assert "input file changed" in result.error.lower()
        assert not result.tasks[0].request.destination.exists()
        assert queue.store.sources() == ()
        assert not list(plan.directory.rglob(".encode-*"))
        changed = original.read_bytes()
        queue.discard(result.tasks[0].identifier)
        assert original.read_bytes() == changed != before
    finally:
        queue.close()


_CRASH_MULTIPLE = """
import os, sys
from pathlib import Path
from openaudiocopy.application.conversion.job import run_conversion
from openaudiocopy.application.conversion.model import WAVE_OUTPUT, ConversionOptions
from openaudiocopy.application.conversion.prepare import prepare_conversion
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.encoding import publication as encoding_publication
from openaudiocopy.encoding.queue import EncodingQueue
root = Path(sys.argv[1])
plan = prepare_conversion(
    tuple(root / f"input-{i}.wav" for i in range(3)), root,
    ConversionOptions((OutputPreset(), WAVE_OUTPUT)), CancellationToken(),
)
place = encoding_publication.place
def interrupted(source, destination):
    place(source, destination)
    os._exit(81)
encoding_publication.place = interrupted
queue = EncodingQueue(workers=1, database=root / "queue.sqlite3")
run_conversion(plan, queue, CancellationToken())
raise AssertionError("No publication occurred")
"""


def test_multi_file_multi_format_batch_recovers_all_consumers(tmp_path: Path) -> None:
    expected = {}
    for index in range(3):
        path = tmp_path / f"input-{index}.wav"
        expected[path] = pcm(5000 + index)
        write_audio(path, expected[path])
    originals = {path: path.read_bytes() for path in expected}
    process = subprocess.run(
        [sys.executable, "-c", _CRASH_MULTIPLE, str(tmp_path)], timeout=30
    )
    assert process.returncode == 81

    queue = EncodingQueue(workers=2, database=tmp_path / "queue.sqlite3")
    try:
        tasks = queue.snapshots()
        assert len(tasks) == 6
        assert all(task.status == EncodingStatus.INTERRUPTED for task in tasks)
        assert queue.interrupted_batches() == ()
        assert queue.store.sources() == ()
        for task in tasks:
            queue.retry(task.identifier)
        finished = queue.wait(
            tuple(task.identifier for task in tasks), CancellationToken()
        )
        assert all(
            task.status == EncodingStatus.COMPLETE and not task.error
            for task in finished
        )
        for task in finished:
            assert (
                read_audio(task.request.destination)
                == expected[task.request.source.path]
            )
            queue.discard(task.identifier)
            assert task.request.destination.exists()
        assert not queue.snapshots()
        assert {path: path.read_bytes() for path in expected} == originals
        assert not list(tmp_path.rglob(".encode-*"))
        assert not list(tmp_path.rglob("*.pcm"))
    finally:
        queue.close()


@pytest.mark.parametrize("position", ["before", "after"])
def test_wave_auxiliary_chunks_warn_without_changing_pcm(
    tmp_path: Path, position: str
) -> None:
    source = tmp_path / "original.wav"
    write_audio(source, pcm())
    wav = source.read_bytes()
    chunk = b"LIST" + struct.pack("<I", 4) + b"INFO"
    payload = wav[12:] + chunk if position == "after" else chunk + wav[12:]
    source.write_bytes(
        b"RIFF" + struct.pack("<I", len(payload) + 4) + b"WAVE" + payload
    )
    plan = prepare_conversion(
        (source,), tmp_path, ConversionOptions(), CancellationToken()
    )
    assert len(plan.warnings) == 1 and "non-audio chunks" in plan.warnings[0]
    queue = EncodingQueue()
    try:
        result = run_conversion(plan, queue, CancellationToken())
        assert result.status == "Completed", result.error
        assert read_audio(result.tasks[0].request.destination) == pcm()
    finally:
        queue.close()
