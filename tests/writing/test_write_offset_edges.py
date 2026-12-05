"""A write correction drops what it shifts off the disc, and every stage says so."""

import json
from pathlib import Path
from typing import Any

import pytest
from pytestqt.qtbot import QtBot
from support.writing import wave_file, writer

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.devices import WriteOptions, WriteProgress, WriteStage
from openaudiocopy.demo.writing import VirtualWriter
from openaudiocopy.ui.writing.results import write_message


@pytest.mark.parametrize("displacement", [-47, 47])
def test_corrected_burn_on_an_offset_recorder_matches_and_counts_lost_audio(
    tmp_path: Path, displacement: int
) -> None:
    path = tmp_path / "audio.wav"
    wave_file(path, 300 * 588)
    cancel = CancellationToken()

    # The recorder places audio `displacement` samples late (or early). As in
    # EAC, that is its write offset, which the burn cancels.
    backend = VirtualWriter(tmp_path / "recorder", write_shift=displacement)
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    before_burn: list[dict[str, Any]] = []

    def progress(value: WriteProgress) -> None:
        if value.stage == WriteStage.WRITING and not before_burn:
            (report,) = (tmp_path / "jobs").glob("write-*.json")
            before_burn.append(json.loads(report.read_text()))

    result = service.write(
        open_files((path,), cancel),
        backend.media,
        WriteOptions(write_offset=displacement),
        cancel,
        progress,
    )
    assert result.written, result.error

    # The disc holds every sample the correction could place, so it matches.
    assert result.verification_status == "Matched"
    assert result.verification is not None
    assert result.verification.matched
    assert result.verification.uncompared_frames == 47

    end = "first" if displacement > 0 else "last"
    dropped = f"The write correction drops the {end} 47 samples of the disc"
    assert any(dropped in line and "audio" in line for line in result.warnings)

    expected = {
        "leading": 47 if displacement > 0 else 0,
        "leading_silent": displacement < 0,
        "trailing": 47 if displacement < 0 else 0,
        "trailing_silent": displacement > 0,
    }
    assert before_burn[0]["dropped_edge_frames"] == expected
    assert before_burn[0]["result"]["status"] == "Writing"
    assert result.report is not None
    saved = json.loads(result.report.read_text())
    assert saved["dropped_edge_frames"] == expected
    assert any(dropped in line for line in saved["result"]["warnings"])


def test_dropped_silence_is_a_note_on_a_successful_write(tmp_path: Path) -> None:
    path = tmp_path / "silent-edges.wav"
    wave_file(path, 300 * 588, value=0)
    cancel = CancellationToken()
    backend = VirtualWriter(tmp_path / "recorder", write_shift=47)
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)

    result = service.write(
        open_files((path,), cancel),
        backend.media,
        WriteOptions(write_offset=-47),
        cancel,
        lambda _: None,
    )
    assert result.verification_status == "Matched"
    assert not result.warnings
    assert any("digital silence" in note for note in result.notes)

    message = write_message(result)
    assert message.heading == "Write successfully finished"
    assert not message.warning
    assert "Read-back: Matched" in message.detail
    assert "digital silence" in message.detail


def test_write_options_state_what_a_correction_drops_before_writing(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = writer(qtbot, tmp_path)
    note = window.write_options.offset_note
    assert note.text() == "" and note.isHidden()

    # A negative write offset is a writer that puts audio early: the audio is
    # sent later, so the end of the disc is lost.
    window.write_offset.setValue(-30)
    assert "last 30 samples of the disc are not written" in note.text()
    assert not note.isHidden()

    window.write_offset.setValue(588)
    assert "first 588 samples of the disc are not written" in note.text()

    window.write_offset.setValue(0)
    assert note.text() == "" and note.isHidden()


def test_written_result_lists_dropped_samples_in_the_window(
    qtbot: QtBot, tmp_path: Path
) -> None:
    source = tmp_path / "audio.wav"
    wave_file(source, 8 * 44100)
    window, _ = writer(qtbot, tmp_path)
    window.set_project(open_files((source,), CancellationToken()))
    window.verify.setChecked(False)
    window.write_offset.setValue(30)
    window.write_layout.click()
    window.write.click()
    qtbot.waitUntil(lambda: window.last_result is not None, timeout=15000)

    assert window.last_result is not None and window.last_result.written
    assert "drops the first 30 samples" in window.status.text()
