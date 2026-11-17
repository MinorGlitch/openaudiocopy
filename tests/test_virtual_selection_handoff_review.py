"""A delayed virtual choice remains owned by the latest user selection."""

from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import test_extraction_results_lifecycle as lifecycle

from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.ui.main_window import MainWindow

extraction_window = lifecycle.extraction_window


def test_pending_playback_handoff_uses_latest_virtual_choice(
    extraction_window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = extraction_window.controller
    callbacks: list[Callable[[], None]] = []
    released = False

    def handoff(action: Callable[[], None]) -> bool:
        if released:
            return False
        callbacks.append(action)
        return True

    workspace = SimpleNamespace(drive=owner.audio_drive, load_record=lambda: None)
    opened = Mock(return_value=workspace)
    delivered = Mock()
    monkeypatch.setattr(owner.playback, "handoff", handoff)
    monkeypatch.setattr("openaudiocopy.ui.controller.open_workspace", opened)
    monkeypatch.setattr(owner, "load_drive", delivered)

    owner.load_virtual("quick", Scenario.CLEAN)
    owner.load_virtual("horizons", Scenario.DAMAGED)
    assert len(callbacks) == 2
    opened.assert_not_called()
    released = True
    callbacks[0]()
    callbacks[1]()

    assert opened.call_count == 1
    assert opened.call_args.args[1].key == "horizons"
    assert opened.call_args.args[2] == Scenario.DAMAGED
    delivered.assert_called_once_with(workspace.drive, workspace=workspace, record=None)
    assert owner._pending_virtual is None
    assert not owner._virtual_selection.isActive()


@pytest.mark.parametrize("replacement", ["clear", "drive"])
def test_explicit_source_change_cancels_old_playback_continuation(
    extraction_window: MainWindow,
    monkeypatch: pytest.MonkeyPatch,
    replacement: str,
) -> None:
    owner = extraction_window.controller
    drive = owner.audio_drive
    assert drive is not None
    callbacks: list[Callable[[], None]] = []
    released = False

    def handoff(action: Callable[[], None]) -> bool:
        if released:
            return False
        callbacks.append(action)
        return True

    opened = Mock(side_effect=AssertionError("Superseded virtual source opened"))
    monkeypatch.setattr(owner.playback, "handoff", handoff)
    monkeypatch.setattr("openaudiocopy.ui.controller.open_workspace", opened)
    owner.load_virtual("quick", Scenario.CLEAN)
    assert len(callbacks) == 1
    released = True
    if replacement == "clear":
        owner.clear_disc()
    else:
        owner.load_drive(drive)
    callbacks[0]()

    opened.assert_not_called()
    assert owner._pending_virtual is None
    assert not owner._virtual_selection.isActive()
    assert owner.audio_drive is (None if replacement == "clear" else drive)
