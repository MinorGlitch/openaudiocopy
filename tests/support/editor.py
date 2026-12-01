"""Audio editor windows, fixtures and view data shared by editor tests."""

import struct
import subprocess
import wave
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest
from openaudiocopy_flac import executable
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMessageBox, QWidget
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.audio import AudioPiece, AudioSnapshot
from openaudiocopy.core.editor.effects import Effect, GlitchRepair, render_effect
from openaudiocopy.core.models.pcm import PcmFormat
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.spectral import BALANCED, PeakEnvelope, SpectralImage
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.ui.editor.analysis import ViewData, ViewRequest
from openaudiocopy.ui.editor.window import EditorWindow
from support.playback import Output, player


def data(first: int = 17, end: int = 16841, colour: int = 20) -> ViewData:
    audio = AudioSnapshot((AudioPiece(None, 0, 20000),))
    request = ViewRequest(audio, first, end, BALANCED, "linear")
    peaks = PeakEnvelope(
        first,
        end - first,
        1024,
        tuple(
            (-(index % 128) * 100, (index % 128) * 100 + 1024) for index in range(1024)
        ),
        tuple(
            (-(index % 128) * 90 - 1024, (index % 128) * 100) for index in range(1024)
        ),
    )
    width, height = 1024, 16
    rgb = bytes(
        component
        for row in range(height)
        for column in range(width)
        for component in ((colour + row) % 256, (column * 5 + 20) % 256, row * 3)
    )
    raster = SpectralImage(
        width, height, width * 3, rgb, height // 2, "linear", 0, 22050, -120, 0
    )
    columns = tuple(
        (
            first + index * (end - first) / width,
            first + (index + 1) * (end - first) / width,
        )
        for index in range(width)
    )
    return ViewData(request, peaks, raster, columns, False)


def write_audio(
    path: Path,
    pcm_format: PcmFormat,
    values: np.ndarray,
    tags: tuple[str, ...] = (),
) -> Path:
    integers = np.rint(values * (1 << (pcm_format.bits_per_sample - 1))).astype("<i4")
    if pcm_format.bits_per_sample == 24:
        raw = integers.view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
    else:
        raw = integers.astype(f"<i{pcm_format.sample_bytes}").tobytes()
    if path.suffix == ".flac":
        source = path.with_suffix(".raw")
        source.write_bytes(raw)
        subprocess.run(
            [
                str(executable()),
                "--silent",
                "--force-raw-format",
                "--endian=little",
                "--sign=signed",
                f"--channels={pcm_format.channels}",
                f"--bps={pcm_format.bits_per_sample}",
                f"--sample-rate={pcm_format.sample_rate}",
                *(f"--tag={tag}" for tag in tags),
                "--output-name",
                str(path),
                str(source),
            ],
            check=True,
            capture_output=True,
        )
    else:
        if pcm_format.bits_per_sample == 8:
            raw = bytes(value ^ 128 for value in raw)
        with wave.open(str(path), "wb") as stream:
            stream.setparams(
                (
                    pcm_format.channels,
                    pcm_format.sample_bytes,
                    pcm_format.sample_rate,
                    0,
                    "NONE",
                    "",
                )
            )
            stream.writeframes(raw)
    return path


def repair_file(
    tmp_path: Path, suffix: str, *, frames: int = 1200, rate: int = 44100
) -> Path:
    samples = np.column_stack((100 + np.arange(frames), -200 - np.arange(frames)))
    samples[50, 0] = 32767
    if frames > 700:
        samples[587, 0] = 32767
        samples[700, 1] = -32768
    return write_audio(
        tmp_path / ("source" + suffix), PcmFormat(rate, 2, 24), samples / 32768
    )


@contextmanager
def repair_editor(
    qtbot: QtBot, path: Path, selection: SampleRange
) -> Iterator[EditorWindow]:
    with player(qtbot) as (service, _outputs):
        editor = EditorWindow(
            path,
            service,
            source_copy=True,
            selection=selection,
            initial_effect=GlitchRepair(1024),
            initial_effect_name="Glitch Removal",
        )
        qtbot.addWidget(editor)
        editor.show()
        try:
            yield editor
        finally:
            editor.reject()
            qtbot.waitUntil(lambda: editor._dismissed, timeout=10000)


@pytest.fixture
def sound_file(tmp_path: Path) -> Path:
    path = tmp_path / "audio.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        stream.writeframes(b"".join(struct.pack("<hh", i, -i) for i in range(16000)))
    return path


@pytest.fixture
def editor(
    qtbot: QtBot, sound_file: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[EditorWindow]:
    output = Output()
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard
    )
    service = PlaybackService(output_factory=lambda: output)
    dialog = EditorWindow(sound_file, service)

    def close(_widget: QWidget) -> None:
        dialog.reject()
        qtbot.waitUntil(lambda: dialog._dismissed, timeout=10000)
        qtbot.waitUntil(service.shutdown, timeout=10000)

    qtbot.addWidget(dialog, before_close_func=close)
    dialog.show()
    qtbot.waitUntil(
        lambda: dialog.document is not None and not dialog.busy, timeout=10000
    )
    yield dialog


def action(dialog: EditorWindow, name: str) -> QAction:
    return next(item for item in dialog.findChildren(QAction) if item.text() == name)


@pytest.fixture
def discard_on_close(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer Discard whenever closing an editor asks about unsaved work."""
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Discard
    )


class MemoryAudio:
    def __init__(self, frames: list[tuple[int, int]]) -> None:
        self.pcm = b"".join(struct.pack("<hh", *frame) for frame in frames)
        self.frames = len(frames)
        self.reads: list[tuple[int, int]] = []

    def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
        cancel.check()
        assert 0 <= start <= start + count <= self.frames
        assert count <= 65_536
        self.reads.append((start, count))
        return self.pcm[start * 4 : (start + count) * 4]


def region(first: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(first), SampleFramePosition(end))


def frames(pcm: bytes) -> list[tuple[int, int]]:
    return list(struct.iter_unpack("<hh", pcm))


def apply(
    source: MemoryAudio,
    effect: Effect,
    first: int = 0,
    end: int | None = None,
    chunk: int = 16384,
) -> bytes:
    selection = region(first, source.frames if end is None else end)
    output = list(
        render_effect(
            source, selection, effect, CancellationToken(), chunk_frames=chunk
        )
    )
    assert all(0 < len(block) <= chunk * 4 and len(block) % 4 == 0 for block in output)
    assert sum(map(len, output)) == selection.frames * 4
    return b"".join(output)
