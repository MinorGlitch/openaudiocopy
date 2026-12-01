"""Addressed Windows raw P-W transfers beneath the shared Q decoder."""

import mmap

import pytest
from support.native_harness import WindowsHarness

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.windows.abi import RAW_READ, RawReadInfo
from openaudiocopy.devices.hardware.windows.errors import device_error


def raw_symbols(sector: int) -> bytes:
    # All eight channel bits vary. Native transport must preserve P-W packing;
    # deciding which Q packets carry valid positions belongs to the decoder.
    return bytes((sector + index * 73) % 256 for index in range(96))


class SubchannelHarness(WindowsHarness):
    def __init__(
        self,
        *,
        maximum: int = 4896,
        pages: int = 128,
        alignment_mask: int = 7,
    ) -> None:
        super().__init__()
        descriptor = bytearray(self.descriptor)
        descriptor[8:12] = maximum.to_bytes(4, "little")
        descriptor[12:16] = pages.to_bytes(4, "little")
        descriptor[16:20] = alignment_mask.to_bytes(4, "little")
        self.descriptor = bytes(descriptor)
        self.transfers: list[tuple[int, int]] = []
        self.length_delta = 0
        self.error: DeviceError | None = None

    def control(
        self,
        handle: int,
        command: int,
        payload: bytes,
        capacity: int,
        *,
        alignment: int = 1,
    ) -> bytes:
        if command != RAW_READ:
            return super().control(
                handle, command, payload, capacity, alignment=alignment
            )
        request = RawReadInfo.from_buffer_copy(payload)
        if request.track_mode != 5:  # SDK TRACK_MODE_TYPE::RawWithSubCode
            return super().control(
                handle, command, payload, capacity, alignment=alignment
            )

        assert handle == 42 and request.disk_offset % 2048 == 0
        assert capacity == request.sector_count * 2448
        self.requests.append(request)
        self.transfers.append((capacity, alignment))
        if self.error is not None:
            raise self.error

        start = request.disk_offset // 2048
        data = b"".join(
            sector.to_bytes(4, "little") * 588 + raw_symbols(sector)
            for sector in range(start, start + request.sector_count)
        )
        self.after_read()
        if self.length_delta < 0:
            return data[: self.length_delta]
        return data + bytes(self.length_delta)


def test_subchannel_uses_cooked_addresses_and_strips_each_main_channel() -> None:
    fixture = SubchannelHarness()
    reader = fixture.open(fixture.devices[0])
    result = reader.subchannel(SectorAddress(900), SectorCount(5), CancellationToken())

    assert result == b"".join(raw_symbols(sector) for sector in range(900, 905))
    assert len(result) == 5 * 96
    assert [
        (request.disk_offset, request.sector_count, request.track_mode)
        for request in fixture.requests
    ] == [(900 * 2048, 2, 5), (902 * 2048, 2, 5), (904 * 2048, 1, 5)]


@pytest.mark.parametrize(
    ("maximum", "pages", "alignment_mask", "expected"),
    [
        (2448, 128, 7, 1),
        (4896, 128, 65535, 2),
        (65536, 1, 7, min(8, mmap.PAGESIZE // 2448)),
    ],
)
def test_subchannel_respects_adapter_byte_page_and_alignment_limits(
    maximum: int, pages: int, alignment_mask: int, expected: int
) -> None:
    fixture = SubchannelHarness(
        maximum=maximum,
        pages=pages,
        alignment_mask=alignment_mask,
    )
    reader = fixture.open(fixture.devices[0])
    result = reader.subchannel(SectorAddress(7), SectorCount(8), CancellationToken())

    assert result == b"".join(raw_symbols(sector) for sector in range(7, 15))
    assert max(request.sector_count for request in fixture.requests) == expected
    assert all(
        capacity <= min(maximum, pages * mmap.PAGESIZE)
        and alignment == max(alignment_mask + 1, mmap.PAGESIZE)
        for capacity, alignment in fixture.transfers
    )


def test_subchannel_recalculates_cached_transfer_limit_after_audio() -> None:
    fixture = SubchannelHarness(maximum=4704)
    reader = fixture.open(fixture.devices[0])
    token = CancellationToken()
    reader.audio(SectorAddress(0), SectorCount(2), token)
    result = reader.subchannel(SectorAddress(2), SectorCount(2), token)

    assert result == raw_symbols(2) + raw_symbols(3)
    assert [request.sector_count for request in fixture.requests] == [2, 1, 1]


@pytest.mark.parametrize("previous_audio", [False, True])
def test_subchannel_rejects_adapter_that_can_only_fit_main_channel(
    previous_audio: bool,
) -> None:
    fixture = SubchannelHarness(maximum=2352)
    reader = fixture.open(fixture.devices[0])
    token = CancellationToken()
    if previous_audio:
        reader.audio(SectorAddress(0), SectorCount(1), token)

    with pytest.raises(DeviceError) as caught:
        reader.subchannel(SectorAddress(0), SectorCount(1), token)
    assert caught.value.code == DeviceErrorCode.UNSUPPORTED
    assert fixture.transfers == []


@pytest.mark.parametrize("length_delta", [-2448, -1, 1])
def test_subchannel_rejects_short_and_excess_transfers(length_delta: int) -> None:
    fixture = SubchannelHarness()
    fixture.length_delta = length_delta
    reader = fixture.open(fixture.devices[0])
    with pytest.raises(DeviceError) as caught:
        reader.subchannel(SectorAddress(0), SectorCount(2), CancellationToken())
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize("during_read", [False, True])
def test_subchannel_cancellation_discards_partial_results(during_read: bool) -> None:
    fixture = SubchannelHarness()
    reader = fixture.open(fixture.devices[0])
    token = CancellationToken()
    if during_read:
        fixture.after_read = token.cancel
    else:
        token.cancel()

    with pytest.raises(JobCancelled):
        reader.subchannel(SectorAddress(0), SectorCount(5), token)
    assert len(fixture.requests) == int(during_read)


def test_subchannel_preserves_unsupported_error_without_cdda_fallback() -> None:
    fixture = SubchannelHarness()
    fixture.error = device_error(50, "Raw subchannel read")
    reader = fixture.open(fixture.devices[0])
    with pytest.raises(DeviceError) as caught:
        reader.subchannel(SectorAddress(0), SectorCount(1), CancellationToken())
    assert caught.value.code == DeviceErrorCode.UNSUPPORTED
    assert len(fixture.requests) == 1


def test_subchannel_rejects_closed_handle_even_with_cached_transfer_limit() -> None:
    fixture = SubchannelHarness()
    reader = fixture.open(fixture.devices[0])
    token = CancellationToken()
    reader.audio(SectorAddress(0), SectorCount(1), token)
    reader.close()

    with pytest.raises(DeviceError) as caught:
        reader.subchannel(SectorAddress(0), SectorCount(1), token)
    assert caught.value.code == DeviceErrorCode.CLOSED
    assert fixture.transfers == []


@pytest.mark.parametrize(
    ("start", "count"),
    [(-151, 1), (0, 0), (0, 65), (0x100000000, 1), (0xFFFFFFFF, 2)],
)
def test_subchannel_rejects_unaddressable_ranges(start: int, count: int) -> None:
    fixture = SubchannelHarness()
    reader = fixture.open(fixture.devices[0])
    with pytest.raises(DeviceError) as caught:
        reader.subchannel(SectorAddress(start), SectorCount(count), CancellationToken())
    assert caught.value.code == DeviceErrorCode.OUT_OF_RANGE
    assert fixture.requests == []


def test_subchannel_preserves_last_unsigned_lba_in_64_bit_byte_offset() -> None:
    fixture = SubchannelHarness()
    reader = fixture.open(fixture.devices[0])
    result = reader.subchannel(
        SectorAddress(0xFFFFFFFF), SectorCount(1), CancellationToken()
    )
    assert result == raw_symbols(0xFFFFFFFF)
    assert fixture.requests[0].disk_offset == 0xFFFFFFFF * 2048
