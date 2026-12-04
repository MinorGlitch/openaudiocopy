"""Session lifecycle and real extraction through an injected hardware backend."""

import wave
from dataclasses import replace
from pathlib import Path

import pytest
from support.builders import plan_for
from support.scripted_drive import ScriptedBackend, ScriptedConnection, full_toc

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.recovery import ReadMode, SecureSettings
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.interfaces import AudioTransfer


def test_loading_and_duplicate_views_share_a_session_lock() -> None:
    backend = ScriptedBackend()
    service = HardwareService(backend)
    token = CancellationToken()
    first = service.load(backend.info.identifier, token)
    second = service.load(backend.info.identifier, token)
    assert all(connection.closed for connection in backend.connections)

    with first.open(first.layout.media_id) as session:
        with pytest.raises(DeviceError) as caught, second.open(second.layout.media_id):
            pytest.fail("Second session should not open")
        assert caught.value.code == DeviceErrorCode.BUSY

        with pytest.raises(DeviceError):
            service.load(backend.info.identifier, token)

        block = session.read(
            SectorAddress(3), SectorCount(2), token, c2=True, bypass_cache=True
        )
        assert block.pcm == backend.raw[3 * 2352 : 5 * 2352]
        assert block.c2_masks == bytes(2 * 588)
        assert block.fresh and block.acquisition_id == 1

    with pytest.raises(DeviceError) as caught:
        session.read(SectorAddress(0), SectorCount(1), token)
    assert caught.value.code == DeviceErrorCode.CLOSED

    with second.open(second.layout.media_id):
        pass
    assert all(connection.closed for connection in backend.connections)


@pytest.mark.parametrize("change", ["generation", "toc", "removed"])
def test_change_during_read_discards_payload_and_invalidates_session(
    change: str,
) -> None:
    backend = ScriptedBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    original = backend.snapshot

    def change_media() -> None:
        if change == "generation":
            backend.snapshot = replace(original, generation="new-insertion-same-toc")
        elif change == "toc":
            backend.snapshot = replace(
                original, toc=full_toc(((1, 0, False), (2, 5, False)))
            )
        else:
            backend.error = DeviceErrorCode.NO_MEDIA

    backend.after_read = change_media
    with drive.open(drive.layout.media_id) as session:
        with pytest.raises(DeviceError) as caught:
            session.read(SectorAddress(0), SectorCount(1), token)
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED

        backend.snapshot, backend.error = original, None
        with pytest.raises(DeviceError) as caught:
            session.read(SectorAddress(0), SectorCount(1), token)
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
    assert backend.reads == 1


def test_cancellation_after_native_read_discards_payload_and_releases_resources() -> (
    None
):
    backend = ScriptedBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    backend.after_read = token.cancel
    with pytest.raises(JobCancelled), drive.open(drive.layout.media_id) as session:
        session.read(SectorAddress(0), SectorCount(1), token)
    assert all(connection.closed for connection in backend.connections)


@pytest.mark.parametrize(
    ("start", "count"), [(-1, 1), (7, 2), (0, 0), (0, 5), (3, 2), (4, 1)]
)
def test_invalid_ranges_never_reach_hardware(start: int, count: int) -> None:
    backend = ScriptedBackend()
    backend.snapshot = replace(
        backend.snapshot, toc=full_toc(((1, 0, False), (2, 4, True)))
    )
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with (
        drive.open(drive.layout.media_id) as session,
        pytest.raises(DeviceError) as caught,
    ):
        session.read(SectorAddress(start), SectorCount(count), token)
    assert caught.value.code == DeviceErrorCode.OUT_OF_RANGE
    assert backend.reads == 0


def test_fast_mode_needs_room_to_line_reads_up(tmp_path: Path) -> None:
    # This drive's four-sector commands hold no overlap and guard sectors.
    backend = ScriptedBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    settings = ExtractionSettings(read_mode=ReadMode.FAST)
    result = ExtractionJob(plan_for(drive, [1], tmp_path, settings), drive, token).run()
    assert result.phase == JobPhase.FAILED
    assert result.failure is not None
    assert "longer commands" in result.failure.message


@pytest.mark.parametrize("mode", [mode for mode in ReadMode if mode != ReadMode.FAST])
def test_hardware_contract_feeds_existing_extraction(
    tmp_path: Path, mode: ReadMode
) -> None:
    backend = ScriptedBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    settings = ExtractionSettings(read_mode=mode, secure=SecureSettings(use_c2=True))
    plan = plan_for(drive, [1, 2], tmp_path, settings)
    result = ExtractionJob(plan, drive, token).run()
    assert result.phase == JobPhase.COMPLETED
    files = sorted(tmp_path.rglob("*.wav"))
    assert len(files) == 2
    decoded = []
    for path in files:
        with wave.open(str(path)) as audio:
            decoded.append(audio.readframes(audio.getnframes()))
    assert b"".join(decoded) == backend.raw
    assert all(connection.closed for connection in backend.connections)


def test_unknown_cache_freshness_never_becomes_an_independent_vote(
    tmp_path: Path,
) -> None:
    backend = ScriptedBackend()
    backend.info = replace(
        backend.info, supports_fresh_reads=False, supports_cache_bypass=False
    )
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.open(drive.layout.media_id) as session:
        block = session.read(SectorAddress(0), SectorCount(1), token)
        assert not block.fresh and block.acquisition_id is None

        backend.transfer_override = AudioTransfer(backend.raw[:2352], fresh=True)
        with pytest.raises(DeviceError) as caught:
            session.read(SectorAddress(0), SectorCount(1), token)
        assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE

    with pytest.raises(ValueError, match="confirmed cache handling"):
        plan_for(drive, [1], tmp_path, ExtractionSettings(read_mode=ReadMode.SECURE))


@pytest.mark.parametrize("policy", [GapPolicy.NEXT, GapPolicy.LEAVE_OUT])
def test_unknown_hardware_gaps_are_not_silently_treated_as_zero(
    tmp_path: Path, policy: GapPolicy
) -> None:
    backend = ScriptedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    assert not drive.layout.gaps_known
    with pytest.raises(ValueError, match="pregap has not been determined"):
        plan_for(drive, [1], tmp_path, ExtractionSettings(gap_policy=policy))


def test_cancellation_during_session_open_closes_connection_and_releases_lock() -> None:
    class CancellingBackend(ScriptedBackend):
        cancel_on_connect = False

        def connect(
            self, identifier: str, cancel: CancellationToken
        ) -> ScriptedConnection:
            connection = super().connect(identifier, cancel)
            if self.cancel_on_connect:
                cancel.cancel()

            return connection

    backend = CancellingBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    cancelled = CancellationToken()
    backend.cancel_on_connect = True
    with (
        pytest.raises(JobCancelled),
        drive.open(drive.layout.media_id, cancel=cancelled),
    ):
        pytest.fail("Cancelled open must not yield a session")
    assert all(connection.closed for connection in backend.connections)

    # The failed open leaves both the service and the drive usable.
    backend.cancel_on_connect = False
    with drive.open(drive.layout.media_id, cancel=token) as session:
        assert (
            session.read(SectorAddress(0), SectorCount(1), token).pcm
            == backend.raw[:2352]
        )


def test_failed_open_after_connect_releases_handle_and_lock() -> None:
    backend = ScriptedBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    original = backend.snapshot
    backend.snapshot = replace(original, generation="replacement")
    with pytest.raises(DeviceError), drive.open(drive.layout.media_id):
        pytest.fail("Changed media must not yield a session")
    assert all(connection.closed for connection in backend.connections)

    backend.snapshot = original
    with drive.open(drive.layout.media_id):
        pass
