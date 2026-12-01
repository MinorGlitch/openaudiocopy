"""READ_TOC_EX length alignment stays at the Windows native boundary."""

import pytest
from support.native_harness import WindowsMetadataHarness

from openaudiocopy.application.disc_metadata import MetadataStatus, read_disc_metadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.windows.abi import READ_TOC_EX

# Independent frozen response also used by the portable parser conformance test.
# Five packs occupy 94 bytes including the header, not a multiple of four or eight.
TEXT = bytes.fromhex(
    "005c0000"
    "80000000416c62756d004f6e65005477f670"
    "800201026f0000000000000000000000ebf3"
    "8f000200000102000200000000000000f133"
    "8f01030000000000000000030400000089e8"
    "8f02040000000000090000000000000067e1"
)


class AlignedMetadataHarness(WindowsMetadataHarness):
    def __init__(
        self,
        alignment: int,
        *,
        padded: bool = False,
        maximum: int = 65535,
    ) -> None:
        super().__init__()
        descriptor = bytearray(self.descriptor)
        descriptor[8:12] = maximum.to_bytes(4, "little")
        descriptor[12:16] = (128).to_bytes(4, "little")
        descriptor[16:20] = (alignment - 1).to_bytes(4, "little")
        self.descriptor = bytes(descriptor)
        self.metadata.text = TEXT
        self.padded = padded
        self.short_at: int | None = None
        self.changed_header = False

    def control(
        self,
        handle: int,
        command: int,
        payload: bytes,
        capacity: int,
        *,
        alignment: int = 1,
    ) -> bytes:
        data = super().control(handle, command, payload, capacity, alignment=alignment)
        if command != READ_TOC_EX or payload != b"\x05\0\0\0":
            return data

        call = len(self.metadata.text_sizes)
        if self.short_at == call:
            return data[:3] if call == 1 else data[: len(TEXT) - 1]
        if self.changed_header and call == 2:
            data = b"\0n" + data[2:]
        if self.padded:
            return data.ljust(capacity, b"\xa5")
        return data


@pytest.mark.parametrize(
    ("alignment", "allocations"),
    [(1, [4, 94]), (4, [4, 96]), (8, [8, 96]), (16, [16, 96])],
)
@pytest.mark.parametrize("padded", [False, True])
def test_aligned_text_survives_session_and_metadata_acquisition(
    alignment: int, allocations: list[int], padded: bool
) -> None:
    fixture = AlignedMetadataHarness(alignment, padded=padded)
    service = HardwareService(fixture.backend)
    token = CancellationToken()
    drive = service.load(service.discover(token)[0].info.identifier, token)
    with drive.inspect(token) as session:
        assert session.read_cd_text(token) == TEXT
    assert fixture.metadata.text_sizes == allocations

    fixture.metadata.text_sizes.clear()
    result = read_disc_metadata(drive, token)
    assert fixture.metadata.text_sizes == allocations
    assert result.text.status == MetadataStatus.READ
    assert result.text.value is not None and len(result.text.value) == 1
    assert {(f.track, f.name): f.value for f in result.text.value[0].fields} == {
        (0, "TITLE"): "Album",
        (1, "TITLE"): "One",
        (2, "TITLE"): "Two",
    }


@pytest.mark.parametrize("alignment", [4, 8])
@pytest.mark.parametrize("short_at", [1, 2])
def test_alignment_does_not_hide_short_header_or_payload(
    alignment: int, short_at: int
) -> None:
    fixture = AlignedMetadataHarness(alignment)
    fixture.short_at = short_at
    token = CancellationToken()
    service = HardwareService(fixture.backend)
    drive = service.load(service.discover(token)[0].info.identifier, token)
    result = read_disc_metadata(drive, token)
    assert result.text.status == MetadataStatus.INVALID
    assert result.text.value is None
    assert result.catalog.status == MetadataStatus.READ


def test_padding_does_not_hide_a_changed_response_header() -> None:
    fixture = AlignedMetadataHarness(8, padded=True)
    fixture.changed_header = True
    reader = fixture.open(fixture.devices[0])
    with pytest.raises(DeviceError) as failure:
        reader.cd_text(CancellationToken())
    assert failure.value.code == DeviceErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize("ushort_limit", [False, True])
def test_aligned_length_is_bounded_before_submitting_the_payload(
    ushort_limit: bool,
) -> None:
    fixture = AlignedMetadataHarness(16, maximum=65536 if ushort_limit else 95)
    if ushort_limit:
        # Structurally aligned packs, but rounding the 65524-byte allocation up
        # to sixteen would exceed Windows' 16-bit READ_TOC_EX length limit.
        fixture.metadata.text = (65522).to_bytes(2, "big") + bytes(65522)
    reader = fixture.open(fixture.devices[0])
    with pytest.raises(DeviceError) as failure:
        reader.cd_text(CancellationToken())
    assert failure.value.code == DeviceErrorCode.UNSUPPORTED
    assert fixture.metadata.text_sizes == [16]


def test_invalid_adapter_alignment_is_not_used_for_allocation() -> None:
    fixture = AlignedMetadataHarness(7)
    reader = fixture.open(fixture.devices[0])
    with pytest.raises(DeviceError) as failure:
        reader.cd_text(CancellationToken())
    assert failure.value.code == DeviceErrorCode.INVALID_RESPONSE
    assert fixture.metadata.text_sizes == []
