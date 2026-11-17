"""Independent conversion UI lifecycle and durable receipt integration probes."""

import json
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from encoding.helpers import pcm
from pytestqt.qtbot import QtBot
from splitting.test_split import read_audio, write_audio
from test_selected_extraction_ui import make_window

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
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.compression_queue import CompressionQueueDialog
from openaudiocopy.ui.workflows.convert_audio import ConvertAudioDialog

from .test_conversion import tagged_flac


def test_removing_completed_queue_rows_preserves_batch_receipt(tmp_path: Path) -> None:
    sources = tuple(tmp_path / name for name in ("First.wav", "Second.wav"))
    for index, source in enumerate(sources):
        write_audio(source, pcm(5000 + index))
    original_inputs = {source: source.read_bytes() for source in sources}
    token = CancellationToken()
    plan = prepare_conversion(sources, tmp_path, ConversionOptions(), token)
    queue = EncodingQueue(database=tmp_path / "queue.sqlite3")
    try:
        result = run_conversion(plan, queue, token)
        assert result.status == "Completed", result.error
        receipt = (plan.directory / "conversion.log").read_text()
        manifest = json.loads((plan.directory / "encoding.json").read_text())
        assert len(manifest["tasks"]) == 2
        for task in result.tasks:
            queue.discard(task.identifier)
            assert (plan.directory / "conversion.log").read_text() == receipt
            assert (
                json.loads((plan.directory / "encoding.json").read_text()) == manifest
            )
        assert not queue.snapshots()
        assert original_inputs == {source: source.read_bytes() for source in sources}
        assert [read_audio(task.request.destination) for task in result.tasks] == [
            pcm(5000),
            pcm(5001),
        ]
    finally:
        queue.close()


@pytest.mark.parametrize("decompress", [False, True])
@pytest.mark.parametrize("close_app", [False, True])
def test_cancel_active_conversion_then_resume_through_queue(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decompress: bool,
    close_app: bool,
) -> None:
    source = tmp_path / ("Original.flac" if decompress else "Original.wav")
    write_audio(source, pcm(22050))
    original = source.read_bytes(), source.stat().st_mtime_ns
    window = make_window(qtbot, tmp_path)
    window.controller.clear_disc()
    queue = window.controller.workspaces.current.encoders
    entered = threading.Event()

    def wait_for_cancel(
        _source: Path,
        destination: Path,
        _expected: PcmDigest,
        _tags: EncoderMetadata,
        _preset: OutputPreset,
        _identity: EncoderIdentity,
        cancel: CancellationToken,
        _progress: Callable[[str, int], None],
    ) -> None:
        destination.write_bytes(b"Unpublished partial output")
        entered.set()
        while True:
            cancel.wait(0.01)

    adapter = WaveAdapter if decompress else FlacAdapter
    dialog = ConvertAudioDialog(
        (source,),
        tmp_path,
        window.controller.settings,
        queue,
        window,
        decompress=decompress,
    )
    window.show_dialog(dialog)
    try:
        qtbot.waitUntil(lambda: dialog.plan is not None and not dialog.busy)
        with monkeypatch.context() as patch:
            patch.setattr(adapter, "encode", staticmethod(wait_for_cancel))
            dialog.start_button.click()
            qtbot.waitUntil(entered.is_set)
            (task,) = queue.snapshots()
            if close_app:
                window.close()
                qtbot.waitUntil(lambda: not window.isVisible())
            else:
                dialog.close_button.click()
                qtbot.waitUntil(lambda: window.active_dialog is None)
                assert not queue.busy
        assert (source.read_bytes(), source.stat().st_mtime_ns) == original
        assert not task.request.destination.exists()
        assert not list(task.request.destination.parent.glob(".encode-*"))

        if close_app:
            window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
            qtbot.addWidget(window)
            window.show()
            queue = window.controller.workspaces.current.encoders
        window.controller.execute("compression_queue")
        controls = window.active_dialog
        assert isinstance(controls, CompressionQueueDialog)
        item = controls.task_list.topLevelItem(0)
        assert item is not None
        item.setSelected(True)
        assert controls.retry_button.isEnabled()
        controls.retry_button.click()
        qtbot.waitUntil(lambda: not queue.busy, timeout=10000)
        (finished,) = queue.snapshots()
        assert finished.status == EncodingStatus.COMPLETE, finished.error
        assert not finished.error
        assert read_audio(finished.request.destination) == pcm(22050)
        assert (source.read_bytes(), source.stat().st_mtime_ns) == original
        assert finished.request.report_directory is not None
        receipt = finished.request.report_directory / "conversion.log"
        assert "Status: Complete" in receipt.read_text()
        controls.close()
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_retry_after_removing_completed_sibling_refreshes_whole_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources = tuple(tmp_path / name for name in ("First.wav", "Second.wav"))
    for index, source in enumerate(sources):
        write_audio(source, pcm(5000 + index))
    token = CancellationToken()
    plan = prepare_conversion(sources, tmp_path, ConversionOptions(), token)
    original_encode = FlacAdapter.encode

    def fail_second(
        source: Path,
        destination: Path,
        expected: PcmDigest,
        tags: EncoderMetadata,
        preset: OutputPreset,
        identity: EncoderIdentity,
        cancel: CancellationToken,
        progress: Callable[[str, int], None],
    ) -> None:
        if destination.stem == "Second":
            raise OSError("Temporarily unavailable")
        original_encode(
            source, destination, expected, tags, preset, identity, cancel, progress
        )

    database = tmp_path / "queue.sqlite3"
    queue = EncodingQueue(database=database)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(FlacAdapter, "encode", staticmethod(fail_second))
            result = run_conversion(plan, queue, token)
        assert result.status == "Failed"
        first, second = result.tasks
        assert first.status == EncodingStatus.COMPLETE
        assert second.status == EncodingStatus.FAILED
        completed_bytes = first.request.destination.read_bytes()
        queue.discard(first.identifier)
    finally:
        queue.close()

    queue = EncodingQueue(database=database)
    try:
        assert len(queue.snapshots()) == 1
        queue.retry(second.identifier)
        (finished,) = queue.wait((second.identifier,), token)
        assert finished.status == EncodingStatus.COMPLETE, finished.error
        receipt = (plan.directory / "conversion.log").read_text()
        assert "Input: First.wav" in receipt
        assert "Input: Second.wav" in receipt
        assert receipt.count("Status: Complete") == 2
        assert "Temporarily unavailable" not in receipt
        records = json.loads((plan.directory / "encoding.json").read_text())
        assert len(records["tasks"]) == 2
        assert {row["status"] for row in records["tasks"]} == {
            EncodingStatus.COMPLETE.value
        }
        queue.discard(second.identifier)
        assert receipt == (plan.directory / "conversion.log").read_text()
        assert first.request.destination.read_bytes() == completed_bytes
        assert read_audio(second.request.destination) == pcm(5001)
    finally:
        queue.close()


def test_menu_presets_naming_losses_and_workspace_isolation(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "Original.flac"
    tagged_flac(source)
    original = source.read_bytes()
    settings = Preferences(tmp_path / "current.cfg")
    settings.update(
        {
            "naming/scheme": "%tracknr2% - %title%",
            "naming/folder": "%albumartist%/%albumtitle%",
        },
        outputs=(OutputPreset(identifier="fast", name="Fast FLAC"), WAVE_OUTPUT),
    )
    window = MainWindow(settings=settings)
    qtbot.addWidget(window)
    window.show()
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.convert_audio.QFileDialog.getOpenFileNames",
        lambda *_: ([str(source)], ""),
    )
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.convert_audio.QFileDialog.getExistingDirectory",
        lambda *_: str(tmp_path),
    )
    normal = window.controller.workspaces.current.encoders
    try:
        assert window.controller.audio_drive is None
        action = window.menus.actions["compress_wavs"]
        assert action.isEnabled()
        action.trigger()
        assert window.active_dialog is None
        dialog = window.document_windows[-1]
        assert isinstance(dialog, ConvertAudioDialog)
        qtbot.waitUntil(lambda: not dialog.busy and dialog.plan is not None)
        assert dialog.plan is not None and len(dialog.plan.requests) == 2
        assert "Artwork will not be retained" in dialog.warnings.toPlainText()

        dialog.output.setCurrentIndex(1)
        qtbot.waitUntil(lambda: not dialog.busy and dialog.plan is not None)
        dialog.use_naming.setChecked(True)
        qtbot.waitUntil(lambda: not dialog.busy and dialog.plan is not None)
        assert dialog.plan is not None and len(dialog.plan.requests) == 1
        request = dialog.plan.requests[0]
        assert request.destination.relative_to(dialog.plan.directory) == Path(
            "fast/Ensemble/Record/02 - Song.flac"
        )
        assert not dialog.warnings.isVisible()
        dialog.start_button.click()
        qtbot.waitUntil(
            lambda: not dialog.busy and dialog.conversion_result is not None,
            timeout=10000,
        )
        assert dialog.conversion_result is not None
        assert dialog.conversion_result.status == "Completed"
        normal_ids = tuple(task.identifier for task in normal.snapshots())
        dialog.accept()

        window.controller.load_virtual("quick")
        virtual = window.controller.workspaces.current.encoders
        assert virtual is not normal and not virtual.snapshots()
        window.menus.actions["decompress"].trigger()
        assert window.active_dialog is None
        dialog = window.document_windows[-1]
        assert isinstance(dialog, ConvertAudioDialog)
        qtbot.waitUntil(lambda: not dialog.busy and dialog.plan is not None)
        assert dialog.queue is virtual
        assert dialog.plan is not None and len(dialog.plan.requests) == 1
        assert dialog.plan.requests[0].preset.codec == "wav"
        assert "Metadata tags" in dialog.warnings.toPlainText()
        dialog.start_button.click()
        qtbot.waitUntil(
            lambda: not dialog.busy and dialog.conversion_result is not None,
            timeout=10000,
        )
        assert dialog.conversion_result is not None
        assert dialog.conversion_result.status == "Completed"
        assert tuple(task.identifier for task in normal.snapshots()) == normal_ids
        assert len(virtual.snapshots()) == 1
        assert read_audio(virtual.snapshots()[0].request.destination) == pcm()
        assert source.read_bytes() == original
        dialog.accept()
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())
