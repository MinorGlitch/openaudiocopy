"""Independent review cases for profile and encoder-dialog integration."""

from pathlib import Path

import pytest
from outputs.helpers import image_drive
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import FlacSettings, OutputPreset
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.preferences import Preferences, Profile, ProfileStore
from openaudiocopy.preferences.cfg import encode_profile, load_profile, save_profile
from openaudiocopy.ui.engine_bridge import EngineBridge
from openaudiocopy.ui.extraction_context import ExtractionContext
from openaudiocopy.ui.workflows.compression_queue import CompressionQueueDialog
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog
from openaudiocopy.ui.workflows.profile_import import ProfileImportDialog
from openaudiocopy.ui.workspace_services import WorkspaceServices

from .helpers import pcm_input, request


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
