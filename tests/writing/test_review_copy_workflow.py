from collections.abc import Callable
from pathlib import Path

from playback.test_ui import close, window_for
from pytestqt.qtbot import QtBot
from shiboken6 import isValid

from openaudiocopy.ui.writing.copy import CopyDiscWindow


def test_closed_copy_window_ignores_pending_source_handoff(
    qtbot: QtBot, tmp_path: Path
) -> None:
    main, _ = window_for(qtbot, tmp_path)
    pending: list[Callable[[], None]] = []
    try:
        main.controller.execute("copy_disc")
        copier = main.document_windows[-1]
        assert isinstance(copier, CopyDiscWindow)
        qtbot.waitUntil(lambda: not copier.busy and copier.media is not None)

        # Drive cleanup can finish after a separate document window was closed.
        copier.handoff = pending.append
        copier.read.click()
        assert len(pending) == 1
        copier.reject()
        qtbot.waitUntil(lambda: not isValid(copier))

        pending[0]()
        assert copier not in main.document_windows
    finally:
        close(qtbot, main)
