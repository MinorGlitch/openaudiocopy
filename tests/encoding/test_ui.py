"""Real Qt settings, native-profile import and compressed extraction commands."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot
from support.encoding import pcm_input, request
from support.outputs import image_drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.encoding import FlacSettings, OutputPreset
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.preferences import Preferences, Profile, ProfileStore
from openaudiocopy.preferences.cfg import encode_profile, load_profile, save_profile
from openaudiocopy.ui.engine_bridge import EngineBridge
from openaudiocopy.ui.extraction_context import ExtractionContext
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.settings.outputs import OutputPresetsPage
from openaudiocopy.ui.workflows.compression_queue import CompressionQueueDialog
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog
from openaudiocopy.ui.workflows.profile_import import ProfileImportDialog
from openaudiocopy.ui.workspace_services import WorkspaceServices


def test_output_presets_stage_edits_and_selected_executable(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preferences = Preferences(tmp_path / "current.cfg")
    original = preferences.output_presets
    cancelled = SettingsDialog("compression", settings=preferences)
    qtbot.addWidget(cancelled)
    page = cancelled.pages["Output Presets"]
    assert isinstance(page, OutputPresetsPage)
    page.codec_options.level.setValue(8)
    cancelled.reject()
    assert preferences.output_presets == original

    accepted = SettingsDialog("compression", settings=preferences)
    qtbot.addWidget(accepted)
    page = accepted.pages["Output Presets"]
    assert isinstance(page, OutputPresetsPage)
    page.name.setText("My archive")
    page.codec_options.level.setValue(8)
    page.enabled.setChecked(False)
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *_args: ("/my encoder", "")
    )
    page._browse()
    page._add()
    page.name.setText("Quick copy")
    page.codec_options.level.setValue(0)
    accepted.accept()
    saved = load_profile(tmp_path / "current.cfg").outputs
    assert saved[0].name == "My archive" and not saved[0].enabled
    assert saved[0].settings == FlacSettings(8) and saved[0].executable == "/my encoder"
    assert saved[1].name == "Quick copy" and saved[1].settings == FlacSettings(0)


@pytest.mark.parametrize("include_outputs", [True, False])
def test_native_profile_import_dialog_preserves_or_explicitly_skips_presets(
    qtbot: QtBot,
    tmp_path: Path,
    include_outputs: bool,
) -> None:
    preferences = Preferences()
    original = preferences.output_presets
    store = ProfileStore(tmp_path / "profiles", preferences)
    incoming = OutputPreset(
        identifier="custom",
        name="Disabled archive",
        settings=FlacSettings(8),
        enabled=False,
    )
    path = tmp_path / "source.cfg"
    save_profile(path, Profile("Source", outputs=(incoming,)))
    dialog = ProfileImportDialog(path, store)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.save_button.isEnabled())
    assert dialog.import_outputs.isChecked()
    dialog.import_outputs.setChecked(include_outputs)
    dialog.save_button.click()
    qtbot.waitUntil(lambda: dialog.saved_name is not None)
    saved = load_profile(tmp_path / "profiles/source.cfg")
    assert saved.outputs == ((incoming,) if include_outputs else original)


@pytest.mark.parametrize("command", ["copy_compressed", "image_compressed"])
def test_compressed_commands_run_real_pipeline(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    window = MainWindow(
        settings=Preferences(tmp_path / "current.cfg"),
        library_path=tmp_path / "library.sqlite3",
    )
    qtbot.addWidget(window)
    window.controller.load_drive(image_drive())
    monkeypatch.setattr(window.controller, "_choose_output_directory", lambda: tmp_path)
    window.controller.execute(command)
    dialog = window.active_dialog
    assert isinstance(dialog, EngineExtractionDialog)
    assert dialog.plan.encodings == (OutputPreset(),)
    dialog.start()
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=10000)
    result = dialog.job_result
    assert result is not None and result.phase == JobPhase.COMPLETED, result
    assert result.outputs and all(
        item.path.suffix == ".flac" for item in result.outputs
    )
    assert not result.retained_audio
    assert result.encodings and all(item.validation for item in result.encodings)
    tasks = window.controller.workspaces.current.extractions
    assert tasks is not None and not tasks.store.has_pending()
    assert tasks.store.load(result.job_id).result == result
    qtbot.waitUntil(lambda: not window.controller.engine.busy)


def test_ready_extraction_handles_queue_retry_becoming_busy(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    """A ready dialog can open its queue and retry an older failed encoding."""
    bridge = EngineBridge()
    workspaces = WorkspaceServices(bridge, bridge)
    queue = workspaces.select(tmp_path / "state").encoders
    source = pcm_input(tmp_path / ".audio")
    output = tmp_path / "existing.flac"
    output.write_bytes(b"existing destination")
    ids = queue.submit((request(source, output),), CancellationToken())
    assert queue.wait(ids, CancellationToken())[0].status == EncodingStatus.FAILED
    output.unlink()
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        encodings=(OutputPreset(),),
    )
    dialog = EngineExtractionDialog(
        plan,
        ExtractionContext(drive=drive),
        bridge,
        available=lambda: not workspaces.busy,
    )
    qtbot.addWidget(dialog)
    queue_dialog = CompressionQueueDialog(dialog, queue=queue)
    qtbot.addWidget(queue_dialog)

    try:
        queue_dialog.sleep_tasks.setChecked(True)
        item = queue_dialog.task_list.topLevelItem(0)
        assert item is not None
        item.setSelected(True)
        queue_dialog._retry()
        queue_dialog.accept()
        assert workspaces.busy and not bridge.busy
        # This is the same slot as pressing Start after closing the queue view.
        # It must stay ready/show a useful message instead of raising from Qt.
        dialog.start()
        assert not dialog.running
    finally:
        queue.cancel()
        queue.wait(ids, CancellationToken())
        assert workspaces.shutdown()


@pytest.mark.parametrize("invalid", ["null", "[]", "false", "123"])
def test_malformed_preset_name_reaches_profile_dialog_validation(
    qtbot: QtBot,
    tmp_path: Path,
    invalid: str,
) -> None:
    path = tmp_path / "source.cfg"
    source = encode_profile(Profile("Source")).decode()
    path.write_text(source.replace('name = "FLAC"', f"name = {invalid}"))
    store = ProfileStore(tmp_path / "profiles", Preferences())
    dialog = ProfileImportDialog(path, store)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    assert not dialog.save_button.isEnabled()
    assert "valid name" in dialog.status.text()
    assert not (tmp_path / "profiles/source.cfg").exists()


def test_native_profile_import_retains_order_and_all_codec_flags(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    presets = (
        OutputPreset(
            identifier="archive",
            name="Archive",
            settings=FlacSettings(8),
            enabled=False,
            executable="/an unavailable executable",
            write_tags=False,
            embed_cover=False,
        ),
        OutputPreset(identifier="fast", name="Fast", settings=FlacSettings(0)),
    )
    path = tmp_path / "source.cfg"
    save_profile(path, Profile("Source", outputs=presets))
    store = ProfileStore(tmp_path / "profiles", Preferences())
    dialog = ProfileImportDialog(path, store)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.save_button.isEnabled())
    dialog.save_button.click()
    qtbot.waitUntil(lambda: dialog.saved_name is not None)
    assert load_profile(tmp_path / "profiles/source.cfg").outputs == presets
