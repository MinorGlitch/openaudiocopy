"""The shared rules every reader applies to what drives return.

Each reader moves bytes to and from its operating system and leaves their
meaning to these functions, so one test covers every platform. Where a real
reply shows the case, it comes from a recording.
"""

import pytest
from support.recordings import WINDOWS_USB_DVD_RW, load_recording, recorded_exchange

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SECTOR_BYTES
from openaudiocopy.devices.hardware.mmc_audio import (
    C2_BYTES,
    pointers_from_block_error_data,
)
from openaudiocopy.devices.hardware.toc import (
    MAX_TOC_BYTES,
    declared_toc,
    declared_toc_size,
)

RECORDING = load_recording(WINDOWS_USB_DVD_RW)
PCM = bytes(range(256)) * 9 + bytes(range(48))


def test_a_padded_toc_transfer_ends_at_the_declared_length() -> None:
    transfer = bytes.fromhex(recorded_exchange(RECORDING, "full TOC")["reply"])

    toc = declared_toc(transfer)

    assert len(transfer) == 513 and len(toc) == 224
    assert not any(transfer[len(toc) :])


@pytest.mark.parametrize(
    ("transfer", "reason"),
    [
        (b"\x00\x02\x01", "Missing full TOC header"),
        (b"\x00\x01\x01\x01", "Invalid full TOC length"),
        (MAX_TOC_BYTES.to_bytes(2, "big") + b"\x01\x01", "Invalid full TOC length"),
        (b"\x00\x0d\x01\x01" + bytes(10), "Incomplete full TOC transfer"),
    ],
)
def test_an_invalid_toc_transfer_is_refused(transfer: bytes, reason: str) -> None:
    with pytest.raises(DeviceError) as caught:
        declared_toc(transfer)
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE
    assert str(caught.value) == reason


def test_a_toc_header_alone_gives_the_size_to_ask_for() -> None:
    assert declared_toc_size(b"\x00\xde\x01\x01") == 224


@pytest.mark.parametrize("pad", [0x00, 0x20])
def test_c2_data_keeps_the_pointers_and_ignores_the_pad_byte(pad: int) -> None:
    # The drive filled the pad byte with 0x20 or left it zero for the same
    # clean sectors.
    tail = bytes.fromhex(
        recorded_exchange(RECORDING, "audio with C2")["sector_tails"][0]
    )
    sector = PCM + tail[:-1] + bytes((pad,))

    assert pointers_from_block_error_data(sector * 2) == (PCM + bytes(C2_BYTES)) * 2


def test_marked_c2_pointers_come_with_a_block_error_byte() -> None:
    pointers = b"\x80" + bytes(292) + b"\x01"

    data = pointers_from_block_error_data(PCM + pointers + b"\x81\x00")

    assert data == PCM + pointers


@pytest.mark.parametrize(
    "tail",
    [
        b"\x80" + bytes(293) + b"\x00\x00",
        bytes(294) + b"\x01\x00",
    ],
    ids=["pointers without block error", "block error without pointers"],
)
def test_a_block_error_byte_must_agree_with_the_pointers(tail: bytes) -> None:
    with pytest.raises(DeviceError) as caught:
        pointers_from_block_error_data(PCM + tail)
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


def test_a_partial_c2_sector_is_refused() -> None:
    with pytest.raises(DeviceError) as caught:
        pointers_from_block_error_data(PCM + bytes(C2_BYTES + 1))
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE
    assert len(PCM) == SECTOR_BYTES
