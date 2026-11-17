import math
import struct
import wave
from pathlib import Path

import pytest

from openaudiocopy.application.editor.files import save_audio
from openaudiocopy.application.editor.noise_audio import (
    positioned_noise,
    prepare_removed_noise,
)
from openaudiocopy.application.editor.noise_profiles import (
    load_noise_profile,
    save_noise_profile,
)
from openaudiocopy.application.editor.storage import PcmStorage
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.editor.filters import (
    NoiseReduction,
    profile_noise,
    render_filter,
)
from openaudiocopy.core.editor.noise import removed_noise
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.demo.editor import example_document

from .effect_helpers import MemoryAudio, frames, region


@pytest.mark.parametrize("channels", (1, 2, 3))
@pytest.mark.parametrize("chunk", (1, 3, 257, 16384))
def test_removed_noise_has_exact_selected_length_and_saturates_difference(
    channels: int, chunk: int
) -> None:
    source = MemoryAudio(
        [(400, 400), (32767, -32768), (-32768, 32767), (21, -43), (99, 99)]
    )
    processed = MemoryAudio(
        [(400, 400), (-32768, 32767), (32767, -32768), (18, -40), (99, 99)]
    )
    blocks = list(
        removed_noise(
            source,
            processed,
            region(1, 4),
            CancellationToken(),
            channels=channels,
            chunk_frames=chunk,
        )
    )
    expected = [(32767, -32768), (-32768, 32767), (3, -3)]
    assert frames(b"".join(blocks)) == [
        (left if channels & 1 else 0, right if channels & 2 else 0)
        for left, right in expected
    ]
    assert sum(map(len, blocks)) == 3 * 4
    assert all(0 < len(block) <= chunk * 4 for block in blocks)
    assert source.reads == processed.reads
    assert all(1 <= first < first + count <= 4 for first, count in source.reads)


@pytest.mark.parametrize("channels", (0, 4, True))
def test_removed_noise_rejects_invalid_channels_before_reading(channels: int) -> None:
    source = MemoryAudio([(1, 2)])
    with pytest.raises(ValueError, match="channel"):
        list(
            removed_noise(
                source, source, region(0, 1), CancellationToken(), channels=channels
            )
        )
    assert not source.reads


@pytest.mark.parametrize("chunk", (0, 65537, True))
def test_removed_noise_rejects_unbounded_chunks(chunk: int) -> None:
    source = MemoryAudio([(1, 2)])
    with pytest.raises(ValueError, match="chunks"):
        list(
            removed_noise(
                source, source, region(0, 1), CancellationToken(), chunk_frames=chunk
            )
        )
    assert not source.reads


def test_removed_noise_rejects_length_changes_and_short_reads() -> None:
    source = MemoryAudio([(1, 2)] * 8)
    longer = MemoryAudio([(1, 2)] * 9)
    with pytest.raises(ValueError, match="length differs"):
        list(removed_noise(source, longer, region(1, 6), CancellationToken()))
    assert not source.reads

    short = MemoryAudio([(1, 2)] * 8)
    short.pcm = short.pcm[:-1]
    with pytest.raises(ValueError, match="incomplete"):
        list(removed_noise(source, short, region(0, 8), CancellationToken()))


def test_cancelled_residual_leaves_no_partial_snapshot(tmp_path: Path) -> None:
    storage = PcmStorage(tmp_path)
    original = storage.append((struct.pack("<hh", 12, -12),), 1, CancellationToken())
    old_length = storage.path.stat().st_size
    token = CancellationToken()

    class InterruptedAudio(MemoryAudio):
        def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
            block = super().read(start, count, cancel)
            if start >= 2:
                cancel.cancel()
            return block

    source = MemoryAudio([(30, 30)] * 8)
    processed = InterruptedAudio([(15, 15)] * 8)
    with pytest.raises(JobCancelled):
        storage.append(
            removed_noise(source, processed, region(0, 8), token, chunk_frames=2),
            8,
            token,
        )

    assert storage.frames == 1
    assert storage.path.stat().st_size == old_length
    assert original.read(0, 1, CancellationToken()) == struct.pack("<hh", 12, -12)


def test_removed_noise_uses_actual_filter_output_and_exports_through_normal_writer(
    tmp_path: Path,
) -> None:
    source = MemoryAudio(
        [
            (
                round(41 * math.sin(2 * math.pi * n / 67)),
                round(1300 * math.cos(2 * math.pi * n / 59)),
            )
            for n in range(8192)
        ]
    )
    selection = region(317, 7201)
    profile = profile_noise(source, region(0, 4096), CancellationToken())
    effect = NoiseReduction(profile, attenuation_db=12, threshold_dbfs=0, channels=1)
    rendered = b"".join(
        render_filter(source, selection, effect, CancellationToken(), chunk_frames=257)
    )
    processed = MemoryAudio(
        frames(
            source.pcm[: selection.start * 4]
            + rendered
            + source.pcm[selection.end * 4 :]
        )
    )
    expected = b"".join(
        struct.pack("<hh", max(-32768, min(32767, before[0] - after[0])), 0)
        for before, after in zip(
            frames(source.pcm[selection.start * 4 : selection.end * 4]),
            frames(rendered),
            strict=True,
        )
    )
    assert any(left for left, _ in frames(expected))

    storage = PcmStorage(tmp_path)
    snapshot = storage.append(
        removed_noise(source, processed, selection, CancellationToken(), channels=1),
        selection.frames,
        CancellationToken(),
    )
    storage.append((bytes(40),), 10, CancellationToken())
    assert snapshot.frames == selection.frames
    assert snapshot.read(0, snapshot.frames, CancellationToken()) == expected

    destination = tmp_path / "removed noise.wav"
    saved = save_audio(snapshot, AudioTags(), destination, None, CancellationToken())
    assert saved.validation.decoded.frames == selection.frames
    with wave.open(str(destination), "rb") as audio:
        assert audio.getparams()[:3] == (2, 2, 44100)
        assert audio.getnframes() == selection.frames
        assert audio.readframes(selection.frames) == expected
    assert not list(tmp_path.glob(".oac-save-*"))


def test_cancelled_removed_noise_export_does_not_publish_partial_file(
    tmp_path: Path,
) -> None:
    storage = PcmStorage(tmp_path)
    snapshot = storage.append(
        (struct.pack("<hh", 12, 0) * 32,), 32, CancellationToken()
    )
    token = CancellationToken()
    destination = tmp_path / "removed noise.wav"

    def progress(_stage: str, _done: int, _total: int) -> None:
        token.cancel()

    with pytest.raises(JobCancelled):
        save_audio(snapshot, AudioTags(), destination, None, token, progress)

    assert not destination.exists()
    assert not list(tmp_path.glob(".oac-save-*"))
    assert snapshot.read(0, 32, CancellationToken()) == struct.pack("<hh", 12, 0) * 32


def test_virtual_workspace_profile_preview_and_audition_share_normal_pipeline(
    tmp_path: Path,
) -> None:
    token = CancellationToken()
    document = example_document(token, tmp_path)
    original = document.snapshot
    profile = profile_noise(original, region(0, 4096), token)
    profile_path = tmp_path / "example.oacnoise"
    save_noise_profile(profile, profile_path, token)
    effect = NoiseReduction(load_noise_profile(profile_path, token), threshold_dbfs=0)
    selection = region(4096, 12288)
    preview = document.prepare(
        selection,
        render_filter(original, selection, effect, token, chunk_frames=257),
        selection.frames,
        "Reduce noise",
        token,
    )
    updates = []
    residual = prepare_removed_noise(
        document.storage,
        preview,
        selection,
        token,
        channels=3,
        progress=lambda done, total: updates.append((done, total)),
    )
    audition = positioned_noise(residual, selection, original)

    assert updates[-1] == (selection.frames, selection.frames)
    assert audition.frames == original.frames
    assert audition.read(0, selection.start, token) == bytes(selection.start * 4)
    assert audition.read(selection.start, selection.frames, token) == residual.read(
        0, selection.frames, token
    )
    assert audition.read(selection.end, 32, token) == bytes(32 * 4)
    assert document.snapshot is original
    assert not document.modified

    destination = tmp_path / "virtual noise.wav"
    save_audio(residual, AudioTags(), destination, None, token)
    with wave.open(str(destination), "rb") as audio:
        assert audio.readframes(selection.frames) == residual.read(
            0, selection.frames, token
        )
