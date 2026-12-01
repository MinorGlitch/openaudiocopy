import pytest
from support.native_harness import LinuxHarness, WindowsHarness

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule


@pytest.mark.parametrize("factory", [LinuxHarness, WindowsHarness])
def test_c2_normalization_preserves_audio_addresses_flags_and_transfer_limits(
    factory: type[LinuxHarness | WindowsHarness],
) -> None:
    fixture = factory()
    token = CancellationToken()
    loaded = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    configured = loaded.with_read_features(
        CacheRule(CacheMethod.UNCACHED), SecureSettings(bypass_cache=False, use_c2=True)
    )
    with configured.open(configured.layout.media_id) as session:
        result = session.read(SectorAddress(2), SectorCount(4), token, c2=True)
    assert result.pcm == fixture.raw[2 * 2352 : 6 * 2352]
    assert result.c2_masks == (b"\x08" + bytes(586) + b"\x01") * 4
    assert result.start == 2 and result.fresh and result.acquisition_id == 1
    if isinstance(fixture, WindowsHarness):
        assert [request.disk_offset // 2048 for request in fixture.requests] == [
            2,
            3,
            4,
            5,
        ]
    assert len(fixture.closed) == len(fixture.opened)
