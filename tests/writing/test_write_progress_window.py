"""The CD Write window: EAC's Track, Buffer, Written and Speed beside CD."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog, QWidget
from pytestqt.qtbot import QtBot
from support.writing import wave_file, writer

from openaudiocopy.core.writing.devices import WriteProgress, WriteStage
from openaudiocopy.core.writing.model import (
    AudioSlice,
    DiscProject,
    DiscTrack,
    WritePlan,
    plan_disc,
)
from openaudiocopy.core.writing.progress import SpeedMeter, write_position
from openaudiocopy.ui.writing.dialogs import WriteProgressDialog


def two_tracks() -> WritePlan:
    return plan_disc(
        DiscProject(
            (
                DiscTrack((AudioSlice("a", 0, 1000 * 588),)),
                DiscTrack((AudioSlice("b", 0, 3000 * 588),)),
            )
        )
    )


def test_the_share_written_places_the_recorder_on_the_disc() -> None:
    plan = two_tracks()
    first, second = plan.tracks
    program = plan.lead_out - plan.session.program

    # Halfway through the program area lies inside the second track.
    position = write_position(plan, WriteProgress(WriteStage.WRITING, 50, 100))
    assert position is not None
    assert position.sector == plan.session.program + program // 2
    assert position.written_bytes == program // 2 * 2352
    assert position.track == 2
    expected = (position.sector - second.start) / (second.end - second.start)
    assert position.track_share == pytest.approx(expected)

    # A recorder that names the track is believed.
    named = write_position(plan, WriteProgress(WriteStage.WRITING, 1, 100, track=1))
    assert named is not None and named.track == first.number
    assert write_position(plan, WriteProgress(WriteStage.WRITING)) is None


def test_speed_is_sectors_per_second_against_audio_playback() -> None:
    meter = SpeedMeter()
    assert meter.add(0.0, 0) is None
    assert meter.add(0.2, 120) is None
    # 600 sectors a second is 8 times audio playback's 75.
    assert meter.add(1.0, 600) == pytest.approx(8.0)
    assert meter.add(5.0, 3000) == pytest.approx(8.0)


@pytest.fixture
def dialog(qtbot: QtBot) -> Iterator[WriteProgressDialog]:
    parent = QWidget()
    qtbot.addWidget(parent)
    # The parent lives as long as the test, and the dialog with it.
    yield WriteProgressDialog(parent)


def test_a_simulation_is_titled_as_one(dialog: WriteProgressDialog) -> None:
    dialog.begin(simulated=True)
    assert dialog.windowTitle() == "CD Write Simulation"
    dialog.begin()
    assert dialog.windowTitle() == "CD Write"


def test_the_window_shows_track_buffer_and_written_megabytes(
    dialog: WriteProgressDialog,
) -> None:
    plan = two_tracks()
    dialog.begin(plan=plan)
    labels = [
        dialog._field_labels[name].text()
        for name in (
            "Track",
            "CD",
            "Status",
            "Buffer",
            "Written",
            "Speed",
            "Time",
            "Est. Remaining",
        )
    ]
    assert labels == [
        "Track",
        "CD",
        "Status",
        "Buffer",
        "Written",
        "Speed",
        "Time",
        "Est. Remaining",
    ]

    dialog.update_progress(WriteProgress(WriteStage.WRITING, 50, 100, buffer=93))

    assert dialog.track.text().startswith("02 · ")
    assert dialog.buffer.value() == 93
    megabytes = (plan.lead_out - plan.session.program) // 2 * 2352 / 1_048_576
    assert dialog.written.text() == f"{megabytes:.2f} MB"

    # The small window keeps only Done and Est. Remaining.
    dialog.set_compact(True)
    assert dialog._field_labels["CD"].text() == "Done"
    assert dialog.buffer.isHidden() and dialog.written.isHidden()
    assert not dialog.remaining.isHidden()


def test_a_virtual_write_fills_buffer_written_and_speed(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "audio.wav"
    wave_file(source, 3000 * 588)
    window, _ = writer(qtbot, tmp_path)
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *_: ([str(source)], ""))
    window.add.click()
    qtbot.waitUntil(lambda: not window.busy)
    shown: list[tuple[int, str]] = []
    progress = window.write_progress
    window.progress_changed.connect(
        lambda _value: shown.append((progress.buffer.value(), progress.written.text()))
    )

    window.write.click()
    qtbot.waitUntil(lambda: window.last_result is not None, timeout=15000)

    assert progress.windowTitle() == "CD Write"
    assert any(buffer == 100 and written != "0.00 MB" for buffer, written in shown)
