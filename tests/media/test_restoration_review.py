"""Cleanup restores the selected request without touching replacement media."""

from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.drive_speed import SpeedReason, SpeedSettings
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.hardware.service import HardwareService

from .helpers import TrayBackend


@pytest.mark.parametrize("requested", [None, 1400])
@pytest.mark.parametrize("ending", ["complete", "cancel", "replace", "refuse"])
def test_restoration_reapplies_selection_and_preserves_media_ownership(
    tmp_path: Path, requested: int | None, ending: str
) -> None:
    backend = TrayBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            lock_tray=True,
            eject_when_read=True,
            use_accuraterip=False,
            speed=SpeedSettings(requested_kbps=requested),
        ),
    )
    if ending == "cancel":
        backend.after_read = token.cancel
    elif ending == "replace":
        backend.after_read = lambda: setattr(
            backend, "snapshot", replace(backend.snapshot, generation="replacement")
        )
    elif ending == "refuse":
        backend.after_read = lambda: setattr(backend, "reject_speed", True)

    result = ExtractionJob(plan, drive, token).run()
    initial = result.drive_control.initial
    assert initial is not None and initial.current_kbps == 4200
    restored = result.drive_control.changes[-1]
    assert restored.reason == SpeedReason.RESTORE
    assert restored.requested_kbps == requested
    speed_commands = [
        command for command in backend.commands if command.startswith("speed:")
    ]
    assert speed_commands == [f"speed:{requested}"] * (1 if ending == "replace" else 2)
    assert not backend.locked
    assert all(connection.closed for connection in backend.connections)

    if ending in ("complete", "refuse"):
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert result.outputs and all(
            output.checked and output.path.is_file() for output in result.outputs
        )
    if ending == "complete":
        assert restored.command_accepted
        assert backend.commands[-3:] == [f"speed:{requested}", "unlock", "eject"]
    else:
        assert "eject" not in backend.commands
        if ending == "cancel":
            assert result.phase == JobPhase.CANCELLED
            assert token.cancelled and restored.command_accepted
        else:
            assert not restored.command_accepted
            assert any(
                "could not be restored" in warning for warning in result.warnings
            )
            if ending == "replace":
                assert result.phase == JobPhase.FAILED
