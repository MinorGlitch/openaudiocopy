"""The Linux reader against what Linux and a real drive returned.

The drive and disc are the ones in the Windows recording. Expected values
come from the recording's description and replies, never from the reader
under test.
"""

import sys
from typing import Any

import pytest
from support.recordings import (
    LINUX_USB_DVD_RW,
    RecordedLinuxIoctl,
    load_recording,
    recorded_exchange,
)

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.units import SECTOR_BYTES, SectorAddress, SectorCount
from openaudiocopy.devices.hardware.linux.native import NativeCd
from openaudiocopy.devices.hardware.mmc_audio import C2_BYTES
from openaudiocopy.devices.hardware.mmc_metadata import EMPTY_CD_TEXT
from openaudiocopy.devices.hardware.toc import decode_toc


@pytest.fixture
def recording() -> dict[str, Any]:
    return load_recording(LINUX_USB_DVD_RW)


@pytest.fixture
def ioctl(recording: dict[str, Any]) -> RecordedLinuxIoctl:
    return RecordedLinuxIoctl(recording)


@pytest.fixture
def reader(recording: dict[str, Any], ioctl: RecordedLinuxIoctl) -> NativeCd:
    return NativeCd(
        3,
        ioctl,
        lambda _fd: None,
        max_transfer_bytes=recording["drive"]["transfer_limit_bytes"],
    )


def test_the_media_generation_joins_disk_sequence_and_change_time(
    reader: NativeCd, recording: dict[str, Any]
) -> None:
    exchanges = recording["exchanges"]
    timed, sequence = (
        bytes.fromhex(entry["reply"])
        for entry in exchanges
        if entry["operation"] == "media generation" and "reply" in entry
    )
    number = int.from_bytes(sequence, sys.byteorder)
    timestamp = int.from_bytes(timed[:8], sys.byteorder, signed=True)

    assert reader.generation(CancellationToken()) == f"{number}:{timestamp}"


def test_the_toc(reader: NativeCd, recording: dict[str, Any]) -> None:
    layout = decode_toc(reader.toc(CancellationToken()), "recorded")

    assert len(layout.tracks) == recording["disc"]["tracks"]
    assert all(track.kind == TrackKind.AUDIO for track in layout.tracks)
    assert layout.lead_out == recording["disc"]["lead_out"]


def test_a_disc_without_cd_text_reads_as_empty(
    reader: NativeCd, recording: dict[str, Any]
) -> None:
    # The drive refused the request with ILLEGAL REQUEST, invalid field in
    # the command, as it did on Windows; it declares that it reads CD-Text.
    refusal = bytes.fromhex(recorded_exchange(recording, "CD-Text")["sense"])
    assert (refusal[2] & 0x0F, refusal[12], refusal[13]) == (5, 0x24, 0)

    assert reader.cd_text(CancellationToken()) == EMPTY_CD_TEXT


def test_catalog_and_isrcs(reader: NativeCd, recording: dict[str, Any]) -> None:
    token = CancellationToken()

    assert reader.catalog(token) == recording["disc"]["catalog"]
    for track, isrc in recording["disc"]["isrc"].items():
        assert reader.isrc(int(track), token) == isrc


def test_read_speed(reader: NativeCd, recording: dict[str, Any]) -> None:
    speed = reader.read_speed(CancellationToken())

    assert speed.current_kbps == recording["drive"]["read_speed_kbps"]


def test_the_tray_locks_and_unlocks(reader: NativeCd) -> None:
    token = CancellationToken()

    reader.set_tray_locked(True, token)
    reader.set_tray_locked(False, token)


def test_c2_pointers_of_clean_sectors(
    reader: NativeCd, recording: dict[str, Any]
) -> None:
    # Through SG_IO the drive returns only the 294 pointer bytes per sector,
    # without the block error and pad bytes Windows asks for.
    tails = recorded_exchange(recording, "audio with C2")["sector_tails"]
    assert {len(bytes.fromhex(tail)) for tail in tails} == {C2_BYTES}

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


def test_a_read_past_the_transfer_limit_is_split(
    reader: NativeCd, recording: dict[str, Any], ioctl: RecordedLinuxIoctl
) -> None:
    # The USB adapter takes at most 120 KB a command: 52 audio sectors.
    limit = recording["drive"]["transfer_limit_bytes"]
    assert (limit, limit // SECTOR_BYTES) == (120 * 1024, 52)

    data = reader.audio(SectorAddress(2000), SectorCount(64), CancellationToken())

    assert len(data) == 64 * SECTOR_BYTES
    reads = [command for command in ioctl.commands if command[0] == 0xBE]
    assert [int.from_bytes(command[2:6], "big") for command in reads] == [2000, 2052]
    assert [int.from_bytes(command[6:9], "big") for command in reads] == [52, 12]
