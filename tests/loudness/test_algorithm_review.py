"""Independent regression probes from the ReplayGain algorithm review."""

import struct
import time
from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from editor.test_ui import editor as editor
from editor.test_ui import sound_file as sound_file
from playback.test_playback import Source, player, region
from pytestqt.qtbot import QtBot

from openaudiocopy.application.editor.files import save_audio
from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.audiofiles.source import DeferredFileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.core.models.encoding import AudioTags, Mp3Settings, OutputPreset
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.playback.model import Playlist
from openaudiocopy.core.playback.source import PlaybackSource
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.ui.editor.window import EditorWindow
from openaudiocopy.ui.task_runner import TaskResult

from .test_outputs import request
from .test_scanner import scan, tone


def test_stop_cancels_deferred_mp3_tag_inspection(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openaudiocopy.audiofiles import mp3

    item = request(tmp_path, "one", OutputPreset(settings=Mp3Settings()))
    queue = EncodingQueue()
    try:
        identifiers = queue.submit((item,), CancellationToken())
        assert not queue.wait(identifiers, CancellationToken())[0].error
    finally:
        queue.close()

    entered = Event()
    delay = True
    original_crc = mp3.crc16

    def slow_crc(data: bytes, value: int = 0) -> int:
        entered.set()
        if delay:
            time.sleep(0.03)
        return original_crc(data, value)

    monkeypatch.setattr(mp3, "crc16", slow_crc)
    with player(qtbot) as (service, _outputs):
        try:
            service.set_gain_mode(GainMode.TRACK)
            service.play(
                DeferredFileSource(item.destination),
                Playlist((region(0, 1000),), ("MP3",)),
            )
            qtbot.waitUntil(entered.is_set)
            service.stop()
            qtbot.waitUntil(lambda: not service.busy, timeout=200)
        finally:
            delay = False


@pytest.mark.parametrize(
    ("mode", "expected"),
    ((GainMode.OFF, 1000), (GainMode.TRACK, 500), (GainMode.ALBUM, 2000)),
)
def test_playback_gain_keeps_volume_separate_and_limits_peaks(
    qtbot: QtBot, mode: GainMode, expected: int
) -> None:
    source = Source(20000)
    source.pcm = struct.pack("<hh", 1000, -1000) * 20000
    tags = AudioTags(
        (
            ("REPLAYGAIN_TRACK_GAIN", "-6.020599913 dB"),
            ("REPLAYGAIN_TRACK_PEAK", "0.5"),
            ("REPLAYGAIN_ALBUM_GAIN", "+20 dB"),
            ("REPLAYGAIN_ALBUM_PEAK", "0.5"),
        )
    )
    with player(qtbot) as (service, outputs):
        service.set_volume(0.25)
        service.set_gain_mode(mode)
        service.play(source, Playlist((region(0, 20000),), ("Audio",)), tags=tags)
        qtbot.waitUntil(lambda: bool(outputs) and outputs[0].closed)
        assert outputs[0].level == 0.25
        assert outputs[0].pcm == struct.pack("<hh", expected, -expected) * 20000


def test_changing_gain_preserves_a_pending_new_source(qtbot: QtBot) -> None:
    first, second = Source(), Source()
    first.block = True
    playlist = Playlist((region(0, 100000),), ("Audio",))
    with player(qtbot) as (service, _outputs):
        try:
            service.play(first, playlist)
            qtbot.waitUntil(lambda: first.active == 1)
            service.play(second, playlist)
            assert service._pending is not None
            assert service._pending[0] is second
            service.set_gain_mode(GainMode.TRACK)
            assert service._pending is not None
            assert service._pending[0] is second
        finally:
            first.released.set()


def test_relative_gate_keeps_actual_blocks_above_threshold() -> None:
    # Independent FFmpeg ebur128 reference: I=-16.1 LUFS, threshold=-26.1.
    # Exact 400 ms/100 ms block gating gives -16.1124292785 LUFS. The quiet
    # blocks' actual level is above the gate even though their bin center is not.
    pcm = tone(3, 16384) + tone(30, 1620)[: 294 * 4410 * 4]
    assert scan(pcm).lufs == pytest.approx(-16.1124292785, abs=0.1)


def test_saved_edit_does_not_restore_old_playback_gain(
    editor: EditorWindow,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = editor.document
    assert doc is not None
    doc.metadata = replace(
        doc.metadata,
        tags=AudioTags(
            (
                ("REPLAYGAIN_TRACK_GAIN", "-12.00 dB"),
                ("REPLAYGAIN_TRACK_PEAK", "0.5"),
            )
        ),
    )
    doc.silence(SampleRange(SampleFramePosition(0), SampleFramePosition(100)), 200)
    assert doc.modified
    saved = save_audio(
        doc.snapshot,
        doc.metadata.tags,
        tmp_path / "edited.flac",
        None,
        CancellationToken(),
    )
    assert not read_file_metadata(saved.path).tags.values
    editor._save_audio = doc.snapshot
    editor._save_selection = False
    editor.task_finished(TaskResult(saved))
    assert not doc.modified
    qtbot.waitUntil(lambda: not editor.working())

    received: list[AudioTags | None] = []

    def play(
        source: PlaybackSource,
        playlist: Playlist,
        position: int = 0,
        *,
        tags: AudioTags | None = None,
    ) -> None:
        received.append(tags)

    monkeypatch.setattr(editor.playback, "play", play)
    editor.playback.set_gain_mode(GainMode.TRACK)
    editor.select(0, 1000)
    editor.play()
    assert received
    assert received[0] is not None
    assert not any(name.startswith("REPLAYGAIN_") for name, _ in received[0].values)
