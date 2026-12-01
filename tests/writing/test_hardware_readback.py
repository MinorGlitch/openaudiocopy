"""Read-back discovers pregaps through hardware sessions, starting with a TOC."""

from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from support.scripted_drive import FakeBackend, FakeConnection, full_toc, msf
from support.subchannel import position_q
from support.writing import wave_file

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WriteResult, WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive, DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.writing.devices import WriteOptions
from openaudiocopy.demo.writing import CONDITIONS, VirtualWriter
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.interfaces import AudioTransfer


class WrittenDisc(FakeBackend):
    def __init__(self, *, second_track: bool = False) -> None:
        super().__init__()
        self.info = replace(self.info, max_read_sectors=SectorCount(32))
        tracks = (
            ((1, 75, False), (2, 375, False)) if second_track else ((1, 75, False),)
        )
        toc = bytearray(full_toc(tracks))
        # A2's P-MSF encodes the lead-out. The TOC deliberately has no INDEX 00.
        toc[34:37] = msf(675 if second_track else 375)
        self.snapshot = replace(self.snapshot, toc=bytes(toc))
        self.positions: list[int] = []
        self.audio_requests: list[tuple[int, int]] = []
        self.position_fault = ""
        self.position_bias = 0

    def connect(self, identifier: str, cancel: CancellationToken) -> WrittenConnection:
        cancel.check()
        assert identifier == self.info.identifier
        connection = WrittenConnection(self)
        self.connections.append(connection)
        return connection


class WrittenConnection(FakeConnection):
    def __init__(self, backend: WrittenDisc) -> None:
        super().__init__(backend)
        self.disc = backend

    def read_subchannel(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> bytes:
        cancel.check()
        self.disc.positions.append(start)
        if self.disc.position_fault == "unsupported":
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "No subchannel support")
        if self.disc.position_fault == "later_gap" and start >= 375:
            raise DeviceError(
                DeviceErrorCode.READ_FAILED, "Unreadable later subchannel"
            )
        if self.disc.position_fault == "replacement":
            self.disc.snapshot = replace(self.disc.snapshot, generation="new-disc")
        if self.disc.position_fault == "cancel":
            cancel.cancel()
        return b"".join(
            position_q(
                address,
                1,
                0 if address < 75 else 1,
                abs(address - 75),
            )
            for address in range(
                start - self.disc.position_bias,
                start + count - self.disc.position_bias,
            )
        )

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        self.disc.audio_requests.append((start, count))
        return super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )


def write_and_read(
    root: Path,
    recorded: bool = True,
    overread: bool = False,
    fault: str = "",
    position_bias: int = 0,
) -> tuple[WriteResult, WrittenDisc]:
    path = root / "audio.wav"
    wave_file(path, (375 if recorded else 300) * 588)
    token = CancellationToken()
    paths = (path,)
    if fault == "later_gap":
        second = root / "second.wav"
        wave_file(second, 300 * 588, value=3456)
        paths = (path, second)
    opened = open_files(paths, token)
    first = replace(
        opened.project.tracks[0],
        index_one=75 * 588 if recorded else 0,
        pregap=0 if recorded else 75,
    )
    opened = replace(
        opened,
        project=replace(opened.project, tracks=(first, *opened.project.tracks[1:])),
    )
    reader = WrittenDisc(second_track=fault == "later_gap")
    writer = VirtualWriter(root / "writer", identifier=reader.info.identifier)
    reader.position_fault = fault
    reader.position_bias = position_bias
    hardware = HardwareService(reader)

    def load(_identifier: str, cancel: CancellationToken) -> AudioDrive:
        reader.snapshot = replace(reader.snapshot, generation=writer.media.generation)
        reader.raw = writer.path.read_bytes()[150 * 2352 :]
        if fault == "damaged":
            reader.raw = bytes((reader.raw[0] ^ 1,)) + reader.raw[1:]
        drive = hardware.load(reader.info.identifier, cancel)
        assert not drive.layout.tracks[0].pregap_known
        assert drive.layout.tracks[0].start == 75
        return drive

    service = WritingService(writer, root / "jobs", load, writer.reserve)
    result = service.write(
        opened,
        writer.media,
        WriteOptions(overread=overread),
        token,
        lambda _: None,
    )
    assert all(connection.closed for connection in reader.connections)
    return result, reader


@pytest.mark.parametrize("overread", [False, True])
@pytest.mark.parametrize("recorded", [False, True])
def test_pregap_readback_discovers_before_reading(
    tmp_path: Path, recorded: bool, overread: bool
) -> None:
    result, reader = write_and_read(tmp_path, recorded, overread)
    assert result.written and result.verification_status == "Matched", result.error
    assert reader.positions and reader.audio_requests[0][0] == 0
    assert result.verification is not None
    assert result.verification.missing_frames == 0


def test_pregap_discovery_calibrates_reported_subchannel_positions(
    tmp_path: Path,
) -> None:
    result, reader = write_and_read(tmp_path, position_bias=3)
    assert result.written and result.verification_status == "Matched", result.error
    assert reader.positions and reader.audio_requests[0][0] == 0


def test_damaged_pregap_is_compared_instead_of_skipped(tmp_path: Path) -> None:
    result, reader = write_and_read(tmp_path, fault="damaged")
    assert result.written and result.verification_status == "Mismatched", result.error
    assert result.verification is not None
    assert result.verification.comparison.mismatched_frames == 1
    assert reader.audio_requests[0][0] == 0


def test_readback_does_not_require_unrelated_gap_discovery(tmp_path: Path) -> None:
    result, reader = write_and_read(tmp_path, fault="later_gap")
    assert result.written and result.verification_status == "Matched", result.error
    assert reader.positions and max(reader.positions) < 375
    assert reader.audio_requests[-1][0] >= 375


@pytest.mark.parametrize("fault", ["unsupported", "replacement", "cancel"])
def test_unconfirmed_pregap_does_not_become_verified_from_the_write_plan(
    tmp_path: Path, fault: str
) -> None:
    result, reader = write_and_read(tmp_path, fault=fault, overread=True)
    assert result.written
    assert result.verification_status == (
        "Cancelled" if fault == "cancel" else "Failed"
    )
    assert not reader.audio_requests
    if fault == "unsupported":
        assert "pregap could not be confirmed" in result.error


def test_readback_rejects_a_replacement_with_matching_audio(tmp_path: Path) -> None:
    token = CancellationToken()
    source = tmp_path / "audio.wav"
    wave_file(source, 300 * 588)
    backend = VirtualWriter(tmp_path / "recorder")
    backend.insert(CONDITIONS[1], token)

    def replacement(identifier: str, cancel: CancellationToken) -> AudioDrive:
        # The written disc is damaged. A clean replacement has the same TOC,
        # so only its insertion identity distinguishes it before comparison.
        with backend.path.open("r+b") as image:
            image.seek(150 * 2352 + 1000)
            value = image.read(1)
            image.seek(-1, 1)
            image.write(bytes([value[0] ^ 1]))
        backend.media = replace(backend.media, generation=uuid4().hex)
        return backend.load(identifier, cancel)

    service = WritingService(
        backend,
        tmp_path / "jobs",
        replacement,
        backend.reserve,
        finish_disc=backend.finish,
    )
    result = service.write(
        open_files((source,), token),
        backend.media,
        WriteOptions(),
        token,
        lambda _: None,
    )

    assert result.written
    assert result.verification_status == "Failed"
    assert result.verification is None
