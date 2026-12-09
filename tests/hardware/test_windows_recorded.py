"""The Windows reader against what Windows and a real drive returned.

Expected values come from the recording's description of the drive and disc,
never from the reader under test.
"""

from typing import Any

import pytest
from support.recordings import (
    WINDOWS_USB_DVD_RW,
    RecordedWindowsKernel,
    load_recording,
    recorded_exchange,
)

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.units import SECTOR_BYTES, SectorAddress, SectorCount
from openaudiocopy.devices.hardware.mmc_audio import C2_BYTES
from openaudiocopy.devices.hardware.mmc_metadata import EMPTY_CD_TEXT
from openaudiocopy.devices.hardware.toc import decode_toc
from openaudiocopy.devices.hardware.windows.discovery import WindowsDevice
from openaudiocopy.devices.hardware.windows.native import NativeCd

DEVICE = WindowsDevice(
    "windows:recorded", "DVD RW USB Device", r"\\?\usbstor#cdrom#recorded", 1
)


@pytest.fixture
def recording() -> dict[str, Any]:
    return load_recording(WINDOWS_USB_DVD_RW)


@pytest.fixture
def reader(recording: dict[str, Any]) -> NativeCd:
    kernel = RecordedWindowsKernel(recording)
    return NativeCd(
        DEVICE,
        kernel.open(DEVICE.path),
        kernel,
        lambda _cancel: (DEVICE,),
    )


def test_the_drive_identity_comes_from_the_storage_descriptor(
    reader: NativeCd, recording: dict[str, Any]
) -> None:
    # This enclosure puts the model in the vendor field and leaves the
    # product blank.
    identity = reader.identity(CancellationToken())

    assert identity is not None
    assert identity.model == recording["drive"]["model"]
    assert identity.firmware == recording["drive"]["firmware"]


def test_the_media_change_count_comes_from_check_verify(
    reader: NativeCd, recording: dict[str, Any]
) -> None:
    # The class driver answers the VERIFY2 request without the count.
    verify2 = recorded_exchange(recording, "media change count, VERIFY2 variant")
    assert verify2["reply"] == ""

    generation = reader.generation(CancellationToken())

    assert generation == f"{DEVICE.arrival}:1"


def test_the_toc_ends_at_its_declared_length(
    reader: NativeCd, recording: dict[str, Any]
) -> None:
    # The class driver reported 513 bytes for this disc's TOC.
    transfer = recorded_exchange(recording, "full TOC")
    assert len(transfer["reply"]) // 2 == 513

    layout = decode_toc(reader.toc(CancellationToken()), "recorded")

    assert len(layout.tracks) == recording["disc"]["tracks"]
    assert all(track.kind == TrackKind.AUDIO for track in layout.tracks)
    assert layout.lead_out == recording["disc"]["lead_out"]


def test_a_disc_without_cd_text_reads_as_empty(reader: NativeCd) -> None:
    # Windows refused the request with error 1; the drive declares that it
    # reads CD-Text, so the disc has none.
    assert reader.cd_text(CancellationToken()) == EMPTY_CD_TEXT


def test_catalog_and_isrcs(reader: NativeCd, recording: dict[str, Any]) -> None:
    token = CancellationToken()

    assert reader.catalog(token) == recording["disc"]["catalog"]
    for track, isrc in recording["disc"]["isrc"].items():
        assert reader.isrc(int(track), token) == isrc


def test_read_speed(reader: NativeCd, recording: dict[str, Any]) -> None:
    speed = reader.read_speed(CancellationToken())

    assert speed.current_kbps == recording["drive"]["read_speed_kbps"]


def test_c2_pointers_of_clean_sectors(
    reader: NativeCd, recording: dict[str, Any]
) -> None:
    # The drive wrote 0x20 into the pad byte after each clean sector's pointers
    # here. It left the same sectors' pad byte zero in another recording.
    tails = recorded_exchange(recording, "audio with C2")["sector_tails"]
    assert {bytes.fromhex(tail)[-1] for tail in tails} == {0x20}

    data = reader.audio(
        SectorAddress(1000), SectorCount(4), CancellationToken(), c2=True
    )

    stride = SECTOR_BYTES + C2_BYTES
    assert len(data) == 4 * stride
    pointers = [
        data[offset + SECTOR_BYTES : offset + stride]
        for offset in range(0, len(data), stride)
    ]
    assert pointers == [bytes(C2_BYTES)] * 4
