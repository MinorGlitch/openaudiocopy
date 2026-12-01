"""Expected recording samples are independent of capture timing and block sizes."""

import random
import struct
import wave
from pathlib import Path
from threading import Event

import pytest
from pytestqt.qtbot import QtBot
from support.playback import Output
from support.recording import Input, capture, finish, pcm, read

from openaudiocopy.core.models.pcm import CD_PCM, PcmFormat
from openaudiocopy.core.recording.history import AudioHistory
from openaudiocopy.core.recording.model import RecordingSettings, RecordingState
from openaudiocopy.recording.files import RecordingFile
from openaudiocopy.recording.session import RecordingSession


@pytest.mark.parametrize("chunks", [(1, 2, 3, 4), (8, 2), (10,)])
def test_history_contains_actual_tail_without_zero_prefix(
    chunks: tuple[int, ...],
) -> None:
    history = AudioHistory(5 * 4, 4)
    position = 1
    for count in chunks:
        history.append(pcm(position, count))
        position += count
    assert b"".join(history.parts) == pcm(6, 5)
    partial = AudioHistory(100 * 4, 4)
    partial.append(pcm(1, 3))
    assert b"".join(partial.parts) == pcm(1, 3)
    with pytest.raises(ValueError, match="incomplete"):
        partial.append(b"x")


def test_trigger_pause_resume_order_and_history_are_exact(tmp_path: Path) -> None:
    settings = RecordingSettings(tmp_path / "recorded.wav", history_seconds=1)
    session = RecordingSession(settings)
    session.start()
    session.send(pcm(1, 3))
    session.send("record")
    session.send(pcm(4, 4))
    session.send("pause")
    session.send(pcm(8, 6))
    session.send("resume")
    session.send(pcm(14, 2))
    finish(session)
    assert session.status.state == RecordingState.COMPLETE
    assert read(settings.destination) == pcm(1, 7) + pcm(14, 2)
    assert session.status.frames == 9
    assert session.status.received_frames == 15
    assert not list(tmp_path.glob(".oac-recording-*"))


def test_interruption_keeps_measured_partial_recording(tmp_path: Path) -> None:
    session = RecordingSession(RecordingSettings(tmp_path / "partial.wav"))
    session.start()
    session.send("record")
    session.send(pcm(1, 10))
    session.stop("Input disconnected")
    finish(session)
    assert session.status.state == RecordingState.FAILED
    assert "disconnected" in session.status.error
    assert read(session.settings.destination) == pcm(1, 10)
    assert session.status.frames == 10


@pytest.mark.parametrize(
    "format", [CD_PCM, PcmFormat(48000, 1, 32), PcmFormat(96000, 2, 32)]
)
def test_native_format_is_preserved(tmp_path: Path, format: PcmFormat) -> None:
    target = tmp_path / "native.wav"
    data = b"\x11" * (41 * format.frame_bytes)
    file = RecordingFile(target, format)
    file.append(data)
    assert file.finish() == target
    assert read(target) == data
    with wave.open(str(target), "rb") as saved:
        assert saved.getframerate() == format.sample_rate
        assert saved.getnchannels() == format.channels
        assert saved.getsampwidth() * 8 == format.bits_per_sample


def test_discard_and_untriggered_loop_publish_nothing(tmp_path: Path) -> None:
    for discard in (False, True):
        session = RecordingSession(
            RecordingSettings(tmp_path / "none.wav", history_seconds=1)
        )
        session.start()
        session.send(pcm(1, 50))
        if discard:
            session.send("record")
        session.stop(discard=discard)
        finish(session)
        assert session.status.path is None
        assert not (tmp_path / "none.wav").exists()
    assert not list(tmp_path.glob(".oac-recording-*"))


def test_slow_disk_overflow_reports_lost_audio_without_blocking_producer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = Event(), Event()
    original = RecordingFile.append

    def blocked(self: RecordingFile, data: bytes) -> None:
        entered.set()
        assert release.wait(5)
        original(self, data)

    monkeypatch.setattr(RecordingFile, "append", blocked)
    session = RecordingSession(RecordingSettings(tmp_path / "partial.wav"))
    session.start()
    session.send("record")
    session.send(pcm(1, 10))
    assert entered.wait(3)
    try:
        with pytest.raises(OSError, match="audio was lost"):
            for _ in range(20):
                session.send(b"\0" * 65536)
    finally:
        release.set()
    finish(session)
    assert session.status.state == RecordingState.FAILED
    assert session.status.path is not None
    assert read(session.status.path).startswith(pcm(1, 10))


def test_publication_conflict_keeps_other_file_unchanged(tmp_path: Path) -> None:
    target = tmp_path / "collision.wav"
    file = RecordingFile(target, CD_PCM)
    file.append(pcm(1, 2))
    target.write_bytes(b"other file")
    with pytest.raises(FileExistsError):
        file.finish()
    assert target.read_bytes() == b"other file"
    assert read(file.temporary) == pcm(1, 2)
    file.discard()


def test_short_writes_and_failed_write_do_not_claim_unwritten_frames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = RecordingFile(tmp_path / "short.wav", CD_PCM)
    original = file.stream.write
    calls = 0

    def short(data: bytes) -> int:
        nonlocal calls
        calls += 1
        return original(data[:3])

    monkeypatch.setattr(file.stream, "write", short)
    file.append(pcm(1, 10))
    assert calls > 1
    assert file.finish() == file.destination
    assert read(file.destination) == pcm(1, 10)


def test_validation_refuses_corrupted_working_audio(tmp_path: Path) -> None:
    file = RecordingFile(tmp_path / "bad.wav", CD_PCM)
    file.append(pcm(1, 10))
    file.stream.seek(44)
    file.stream.write(b"bad!")
    with pytest.raises(ValueError, match="validation"):
        file.finish()
    assert not file.destination.exists()
    file.discard()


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
