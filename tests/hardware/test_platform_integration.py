"""Exercise both real native adapters through loading, sessions and WAV extraction."""

import wave
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.service import platform_backend

from .native_fakes import LinuxHarness, WindowsHarness


@pytest.mark.parametrize("factory", [LinuxHarness, WindowsHarness])
def test_native_adapter_extracts_exact_audio(
    factory: type[LinuxHarness | WindowsHarness], tmp_path: Path
) -> None:
    harness = factory()
    token = CancellationToken()
    (listing,) = harness.backend.discover(token)
    assert listing.media_present
    assert not listing.info.supports_fresh_reads
    assert not listing.info.supports_c2 and not listing.info.supports_cache_bypass
    drive = HardwareService(harness.backend).load(listing.info.identifier, token)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SEQUENTIAL),
    )
    result = ExtractionJob(plan, drive, token).run()
    assert result.phase == JobPhase.COMPLETED
    decoded = []
    for path in sorted(tmp_path.rglob("*.wav")):
        with wave.open(str(path)) as stream:
            decoded.append(stream.readframes(stream.getnframes()))
    assert b"".join(decoded) == harness.raw
    assert len(harness.closed) == len(harness.opened)


@pytest.mark.parametrize("factory", [LinuxHarness, WindowsHarness])
@pytest.mark.parametrize("failure", ["media", "cancel", "short"])
def test_native_read_failure_discards_output_and_closes(
    factory: type[LinuxHarness | WindowsHarness], failure: str
) -> None:
    harness = factory()
    token = CancellationToken()
    drive = HardwareService(harness.backend).load(harness.devices[0].identifier, token)
    if failure == "media":
        harness.after_read = harness.change_media
    elif failure == "cancel":
        harness.after_read = token.cancel
    else:
        harness.raw = harness.raw[:2351]

    exception = JobCancelled if failure == "cancel" else DeviceError
    with (
        pytest.raises(exception) as caught,
        drive.open(drive.layout.media_id) as session,
    ):
        session.read(SectorAddress(0), SectorCount(1), token)
    if isinstance(caught.value, DeviceError):
        expected = (
            DeviceErrorCode.MEDIA_CHANGED
            if failure == "media"
            else DeviceErrorCode.INVALID_RESPONSE
        )
        assert caught.value.code == expected
    assert len(harness.closed) == len(harness.opened)


@pytest.mark.parametrize("factory", [LinuxHarness, WindowsHarness])
def test_native_connections_allow_c2_probing_without_claiming_freshness(
    factory: type[LinuxHarness | WindowsHarness],
) -> None:
    harness = factory()
    token = CancellationToken()
    connection = harness.backend.connect(harness.devices[0].identifier, token)
    try:
        transfer = connection.read_audio(
            SectorAddress(0), SectorCount(1), token, c2=True, bypass_cache=False
        )
        assert (
            transfer.c2_pointers and not transfer.fresh and len(transfer.data) == 2646
        )
        assert not connection.info.supports_c2
        with pytest.raises(DeviceError) as caught:
            connection.read_audio(
                SectorAddress(0), SectorCount(1), token, c2=False, bypass_cache=True
            )
        assert caught.value.code == DeviceErrorCode.UNSUPPORTED
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("platform", "name"),
    [
        ("linux", "LinuxBackend"),
        ("win32", "WindowsBackend"),
        ("darwin", "MacOSBackend"),
    ],
)
def test_factory_loads_only_the_selected_adapter(
    monkeypatch: pytest.MonkeyPatch, platform: str, name: str
) -> None:
    monkeypatch.setattr("openaudiocopy.devices.hardware.service.sys.platform", platform)
    assert type(platform_backend()).__name__ == name
