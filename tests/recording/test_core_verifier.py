"""Independent recording boundary and storage probes."""

import random
import struct
from pathlib import Path

import pytest
from playback.test_playback import Output
from pytestqt.qtbot import QtBot

from openaudiocopy.core.models.pcm import PcmFormat
from openaudiocopy.core.recording.history import AudioHistory
from openaudiocopy.core.recording.model import RecordingSettings, RecordingState
from openaudiocopy.recording.files import RecordingFile
from openaudiocopy.recording.session import RecordingSession

from .test_capture import Input, capture
from .test_session import finish, pcm, read


@pytest.mark.parametrize("command", ["stop", "pause", "record"])
def test_commands_preserve_all_audio_already_available_in_native_buffer(
    qtbot: QtBot, tmp_path: Path, command: str
) -> None:
    # 1/3 second at 192 kHz fits the native half-second capture buffer.
    # Stop is queued before the first 10 ms timer poll can run.
    source = Input()
    blocks = [bytes([index]) * 32768 for index in range(16)]
    for block in blocks:
        source.blocks.put(block)

    with capture(qtbot) as service:
        destination = tmp_path / "stop-tail.wav"
        service.start(
            RecordingSettings(
                destination,
                format=PcmFormat(192000, 2, 32),
                history_seconds=1,
            ),
            "input",
            lambda: source,
            Output,
            record=command != "record",
        )
        if command != "stop":
            service.command(command)
        service.command("stop")
        qtbot.waitUntil(lambda: not service._timer.isActive())

        assert source.closed
        assert service.status.state == RecordingState.COMPLETE
        assert read(destination) == b"".join(blocks)


def test_random_history_wraparound_preserves_last_complete_frames() -> None:
    randomizer = random.Random(39421)
    for _ in range(200):
        capacity = randomizer.randrange(1, 400)
        history = AudioHistory(capacity * 8, 8)
        expected = b""
        for position in range(50):
            count = randomizer.randrange(1, 700)
            block = struct.pack("<ii", position, -position) * count
            history.append(block)
            expected = (expected + block)[-capacity * 8 :]
            assert b"".join(history.parts) == expected
            assert history.size == len(expected)


def test_partial_disk_write_is_removed_and_prior_audio_stays_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = RecordingFile.append
    injected = False

    def append(file: RecordingFile, data: bytes) -> None:
        nonlocal injected
        if file.size and not injected:
            injected = True
            write = file.stream.write

            def partial_write(block: bytes) -> int:
                write(block[:3])
                raise OSError("Disk full")

            with monkeypatch.context() as patch:
                patch.setattr(file.stream, "write", partial_write)
                original(file, data)
        else:
            original(file, data)

    monkeypatch.setattr(RecordingFile, "append", append)
    destination = tmp_path / "partial-disk.wav"
    session = RecordingSession(RecordingSettings(destination))
    session.start()
    session.send("record")
    session.send(pcm(1, 20))
    session.send(pcm(21, 10))
    finish(session)

    assert injected
    assert session.status.state == RecordingState.FAILED
    assert "Disk full" in session.status.error
    assert session.status.frames == 20
    assert read(destination) == pcm(1, 20)


def test_publish_cleanup_failure_preserves_saved_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unlink = Path.unlink

    def fail_working_cleanup(path: Path, missing_ok: bool = False) -> None:
        if path.name.startswith(".oac-recording-"):
            raise OSError("Directory temporarily unavailable")
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", fail_working_cleanup)
    destination = tmp_path / "cleanup.wav"
    session = RecordingSession(RecordingSettings(destination))
    session.start()
    session.send("record")
    session.send(pcm(1, 20))
    finish(session)

    assert session.status.state == RecordingState.COMPLETE
    assert session.status.path == destination
    assert read(destination) == pcm(1, 20)
