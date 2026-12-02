"""Ownership, insertion changes and extraction cleanup through real sessions."""

from dataclasses import replace
from pathlib import Path

import pytest
from support.builders import plan_for
from support.media import TrayBackend

from openaudiocopy.application.media import check_disc
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.drive_speed import SpeedReason, SpeedSettings
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.hardware.service import HardwareService


def extraction(
    backend: TrayBackend,
    destination: Path,
    token: CancellationToken | None = None,
    *,
    operation: ExtractionOperation = ExtractionOperation.TEST_COPY,
    compressed: bool = False,
) -> ExtractionJob:
    token = token or CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        destination,
        ExtractionSettings(
            lock_tray=True,
            eject_when_read=True,
            use_accuraterip=False,
            speed=SpeedSettings(requested_kbps=1400),
        ),
        operation=operation,
        encodings=(OutputPreset(),) if compressed else (),
    )
    return ExtractionJob(plan, drive, token)


@pytest.mark.parametrize("operation", list(ExtractionOperation))
def test_eject_follows_restore_unlock_and_all_reads(
    tmp_path: Path, operation: ExtractionOperation
) -> None:
    backend = TrayBackend()
    result = extraction(backend, tmp_path, operation=operation).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert backend.commands == ["lock", "speed:1400", "speed:1400", "unlock", "eject"]
    assert not backend.locked
    assert all(c.closed for c in backend.connections)


@pytest.mark.parametrize("failure", ["cancel", "read", "media"])
def test_failed_or_cancelled_extraction_releases_tray_without_eject(
    tmp_path: Path, failure: str
) -> None:
    backend = TrayBackend()
    token = CancellationToken()
    job = extraction(backend, tmp_path, token)
    if failure == "cancel":
        backend.after_read = token.cancel
    elif failure == "read":
        backend.after_read = lambda: setattr(
            backend, "error", DeviceErrorCode.READ_FAILED
        )
    else:
        backend.after_read = lambda: setattr(
            backend, "snapshot", replace(backend.snapshot, generation="second")
        )
    result = job.run()
    assert result.phase in (JobPhase.FAILED, JobPhase.CANCELLED)
    assert not backend.locked
    assert "eject" not in backend.commands
    assert all(c.closed for c in backend.connections)


def test_file_write_errors_release_the_tray_after_every_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = TrayBackend()
    job = extraction(backend, tmp_path)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("Disk full")

    monkeypatch.setattr("openaudiocopy.core.jobs.runner.publish_wave", fail)
    result = job.run()

    # As in EAC, files that cannot be written are reported in their items and
    # the extraction goes on; every read finished, so the disc is ejected.
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert not result.outputs
    assert {error.message for error in result.output_errors} == {"Disk full"}
    assert not backend.locked
    assert backend.commands[-2:] == ["unlock", "eject"]
    assert all(c.closed for c in backend.connections)


@pytest.mark.parametrize("failure", ["restore", "unlock", "eject"])
def test_optional_cleanup_failure_is_reported_and_preserves_audio(
    tmp_path: Path, failure: str
) -> None:
    backend = TrayBackend()
    if failure == "restore":
        backend.after_read = lambda: setattr(backend, "reject_speed", True)
    backend.unlock_failures = int(failure == "unlock")
    backend.reject_eject = failure == "eject"
    result = extraction(backend, tmp_path).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.outputs and all(output.path.is_file() for output in result.outputs)
    assert result.warnings
    assert not backend.locked
    assert "eject" not in backend.commands


def test_tray_and_poll_cannot_interrupt_owned_session() -> None:
    backend = TrayBackend()
    hardware = HardwareService(backend)
    token = CancellationToken()
    drive = hardware.load(backend.info.identifier, token)
    with drive.open(drive.layout.media_id) as session:
        assert (
            check_disc(hardware, drive.info.identifier, drive, token).error
            == DeviceErrorCode.BUSY
        )
        for action in (
            lambda: drive.eject(token),
            lambda: hardware.close_tray(drive.info.identifier, token),
            lambda: hardware.discover(token),
        ):
            with pytest.raises(DeviceError) as error:
                action()
            assert error.value.code == DeviceErrorCode.BUSY
        assert (
            session.read(SectorAddress(0), SectorCount(1), token).pcm
            == backend.raw[:2352]
        )
    assert backend.commands == []


def test_same_toc_reinsertion_invalidates_old_drive_and_eject() -> None:
    backend = TrayBackend()
    hardware = HardwareService(backend)
    token = CancellationToken()
    old = hardware.load(backend.info.identifier, token)
    assert check_disc(hardware, old.info.identifier, old, token).drive is old
    backend.snapshot = replace(backend.snapshot, generation="insertion-2")
    new = check_disc(hardware, old.info.identifier, old, token).drive
    assert new is not None and new.layout.media_id != old.layout.media_id
    with pytest.raises(DeviceError) as error:
        old.eject(token)
    assert error.value.code == DeviceErrorCode.MEDIA_CHANGED
    assert not backend.commands
    new.eject(token)
    assert (
        check_disc(hardware, new.info.identifier, new, token).error
        == DeviceErrorCode.NO_MEDIA
    )
    hardware.close_tray(new.info.identifier, token)
    assert check_disc(hardware, new.info.identifier, new, token).drive is not None


def test_file_encoding_finishes_after_drive_restoration_and_eject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = TrayBackend()
    job = extraction(backend, tmp_path, compressed=True)
    finish = job._finish_encoding
    reached: list[bool] = []

    def finish_after_eject() -> None:
        assert backend.commands[-3:] == ["speed:1400", "unlock", "eject"]
        assert not backend.locked and all(c.closed for c in backend.connections)
        reached.append(True)
        finish()

    monkeypatch.setattr(job, "_finish_encoding", finish_after_eject)
    result = job.run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert reached == [True]
    assert len(result.outputs) == 2
    assert all(
        output.path.suffix == ".flac" and output.checked for output in result.outputs
    )


@pytest.mark.parametrize("requested", [None, 1400])
@pytest.mark.parametrize("ending", ["complete", "cancel", "replace", "refuse"])
def test_restoration_reapplies_selection_and_preserves_media_ownership(
    tmp_path: Path, requested: int | None, ending: str
) -> None:
    backend = TrayBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    plan = plan_for(
        drive,
        [1, 2],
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
