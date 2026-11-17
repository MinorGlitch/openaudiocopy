"""Independent editor boundary, history and publication checks."""

import math
import random
import struct
import wave
from pathlib import Path

import pytest

from openaudiocopy.application.editor.document import AudioDocument
from openaudiocopy.application.editor.files import open_document, save_audio
from openaudiocopy.application.editor.storage import PcmStorage
from openaudiocopy.audiofiles.metadata import FileMetadata
from openaudiocopy.core.control import CancellationToken, JobCancelled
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

from .effect_helpers import MemoryAudio, apply, region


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
