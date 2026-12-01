"""Queue recovery follows the selected workspace and uses actual UI actions."""

from pathlib import Path

from pytestqt.qtbot import QtBot
from support.encoding import decode, pcm, pcm_input, request

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.compression_queue import CompressionQueueDialog


def test_real_and_virtual_queues_restore_separately(
    qtbot: QtBot, tmp_path: Path
) -> None:
    path = tmp_path / "settings" / "current.cfg"
    window = MainWindow(settings=Preferences(path))
    qtbot.addWidget(window)
    normal = window.controller.workspaces.current.encoders
    normal_ids = normal.submit(
        (
            request(
                pcm_input(tmp_path / "normal" / ".audio"),
                tmp_path / "normal" / "out.flac",
            ),
        ),
        CancellationToken(),
        deferred=True,
    )
    window.controller.load_virtual("quick")
    virtual = window.controller.workspaces.current.encoders
    assert virtual is not normal and virtual.snapshots() == ()
    virtual_ids = virtual.submit(
        (
            request(
                pcm_input(tmp_path / "virtual" / ".audio"),
                tmp_path / "virtual" / "out.flac",
            ),
        ),
        CancellationToken(),
        deferred=True,
    )
    window.close()
    qtbot.waitUntil(lambda: not window.isVisible())
    restored = MainWindow(settings=Preferences(path))
    qtbot.addWidget(restored)
    assert (
        tuple(
            task.identifier
            for task in restored.controller.workspaces.current.encoders.snapshots()
        )
        == normal_ids
    )
    restored.controller.load_virtual("quick")
    queue = restored.controller.workspaces.current.encoders
    assert tuple(task.identifier for task in queue.snapshots()) == virtual_ids
    assert queue.snapshots()[0].status == EncodingStatus.INTERRUPTED
    dialog = CompressionQueueDialog(restored, queue=queue)
    qtbot.addWidget(dialog)
    item = dialog.task_list.topLevelItem(0)
    assert item is not None
    item.setSelected(True)
    assert dialog.retry_button.text() == "Resume" and dialog.retry_button.isEnabled()
    dialog.retry_button.click()
    qtbot.waitUntil(lambda: not queue.busy, timeout=15000)
    assert queue.snapshots()[0].status == EncodingStatus.COMPLETE
    assert decode(tmp_path / "virtual" / "out.flac") == pcm()
    assert not (tmp_path / "normal" / "out.flac").exists()
    dialog.close()
    restored.close()


def test_queue_dialog_stops_polling_after_service_closes(
    qtbot: QtBot, tmp_path: Path
) -> None:
    from openaudiocopy.encoding.queue import EncodingQueue

    queue = EncodingQueue(database=tmp_path / "queue.sqlite3")
    dialog = CompressionQueueDialog(queue=queue)
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog._timer.isActive()
    queue.close()
    qtbot.waitUntil(lambda: not dialog._timer.isActive())
    dialog.close()
