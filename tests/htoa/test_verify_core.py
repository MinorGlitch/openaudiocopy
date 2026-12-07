"""Independent first-pregap checks at Q, command and output boundaries."""

import ctypes
import time
from dataclasses import replace
from pathlib import Path

import pytest
from support.native_harness import LinuxHarness
from support.overreading import WindowsEdges
from support.subchannel import QDisc, example, position_q, track

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.discovery import discover_layout
from openaudiocopy.core.layout.first_pregap import (
    detect_first_pregap,
    discover_first_pregap,
)
from openaudiocopy.core.layout.interfaces import DiscoveryPolicy, InconclusiveLayout
from openaudiocopy.core.layout.observations import PositionReader
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.disc import DiscLayout, DriveInfo, TrackIndex
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.core.verification.ctdb.disc import disc_geometry
from openaudiocopy.demo.catalog import album_by_key
from openaudiocopy.devices.hardware.linux.native import SG_IO, SgRequest
from openaudiocopy.devices.hardware.macos.ioctl import READ_CD, ReadRequest
from openaudiocopy.devices.hardware.macos.ioctl import NativeCd as MacCD
from openaudiocopy.devices.hardware.windows.scsi import (
    SCSI_PASS_THROUGH,
    ScsiPassThrough,
)


class CountdownDisc:
    def __init__(self, *, zero_ending: bool) -> None:
        self.layout = album_by_key("quick").layout
        self.zero_ending = zero_ending

    def read_subchannel(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> bytes:
        cancel.check()
        assert count == 1
        return position_q(
            start, 1, 0, self.layout.tracks[0].start - start - self.zero_ending
        )


@pytest.mark.parametrize("zero_ending", [False, True])
def test_both_countdown_conventions_preserve_absolute_boundaries(
    zero_ending: bool,
) -> None:
    source = CountdownDisc(zero_ending=zero_ending)
    result = discover_first_pregap(source, CancellationToken())
    assert result.layout.tracks[0].pregap_start == -150
    assert result.layout.tracks[0].start == 300


def test_changed_countdown_convention_is_not_accepted_as_contiguous() -> None:
    source = CountdownDisc(zero_ending=False)
    reader = PositionReader(
        source, CancellationToken(), DiscoveryPolicy(), None, time.monotonic
    )
    assert reader.position(-1, confirm=True).absolute == -1
    source.zero_ending = True
    with pytest.raises(InconclusiveLayout, match="timing"):
        reader.position(-2, confirm=True)


def test_rejected_position_does_not_choose_another_tracks_countdown() -> None:
    class ZeroEndingDisc(QDisc):
        def packet(self, address: int) -> bytes:
            track = next(
                t
                for t in reversed(self.truth.tracks)
                if t.pregap_start <= address < t.end
            )
            if address < track.start:
                return position_q(address, track.number, 0, track.start - address - 1)
            return super().packet(address)

    source = ZeroEndingDisc(example())
    # This packet is CRC-valid and correctly addressed, but belongs to track 2
    # outside its possible extent. It must not influence later valid track-2 Q.
    source.filter = lambda at, raw: position_q(at, 2, 0, 100 - at) if at == 1 else raw
    result = discover_layout(source, CancellationToken(), include_indices=False)
    assert not result.issues
    assert [track.pregap_start for track in result.layout.tracks] == [0, 95]


@pytest.mark.parametrize("zero_ending", [False, True])
def test_calibration_and_zero_ending_countdown_work_together(zero_ending: bool) -> None:
    class ShiftedDisc(QDisc):
        def packet(self, address: int) -> bytes:
            track = next(
                t
                for t in reversed(self.truth.tracks)
                if t.pregap_start <= address < t.end
            )
            if address < track.start:
                return position_q(
                    address, track.number, 0, track.start - address - zero_ending
                )
            return super().packet(address)

        def read_subchannel(
            self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
        ) -> bytes:
            cancel.check()
            assert count == 1
            return self.packet(start - 3)

    album = album_by_key("quick").layout
    # Every INDEX01 has an INDEX00 predecessor. A track without a pregap would
    # hide the inconsistent countdown handling by providing a fallback anchor.
    known = replace(
        album, tracks=album.tracks[:2], lead_out=album.tracks[1].end, sessions=()
    )
    first = replace(
        known.tracks[0],
        indices=(TrackIndex(0, SectorAddress(-150)), *known.tracks[0].indices[1:]),
    )
    source = ShiftedDisc(replace(known, tracks=(first, known.tracks[1])))
    source.layout = known
    result = detect_first_pregap(source, CancellationToken())
    assert result.reached_limit, result.reason
    assert result.layout.tracks[0].pregap_start == -150


@pytest.mark.parametrize("known", [False, True])
def test_first_index_at_zero_can_calibrate_against_negative_pregap(known: bool) -> None:
    class ShiftedDisc(QDisc):
        def read_subchannel(
            self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
        ) -> bytes:
            cancel.check()
            assert count == 1
            return self.packet(start - 3)

    truth = DiscLayout(
        "one-track", (track(1, 0, 1000, (0, -150), (1, 0)),), SectorAddress(1000)
    )
    source = ShiftedDisc(truth)
    source.layout = replace(
        truth,
        tracks=(
            replace(
                truth.tracks[0],
                indices=truth.tracks[0].indices[1:],
                pregap_known=known,
            ),
        ),
    )
    result = detect_first_pregap(source, CancellationToken())
    assert result.reached_limit, result.reason
    assert result.layout.tracks[0].pregap_start == -150


@pytest.mark.parametrize("detect_first", [False, True])
def test_zero_boundary_alone_cannot_establish_an_empty_pregap(
    detect_first: bool,
) -> None:
    class NoEarlierPositions(QDisc):
        def read_subchannel(
            self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
        ) -> bytes:
            cancel.check()
            if start < 0:
                raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Negative Q unavailable")
            return self.packet(start)

    truth = DiscLayout("one-track", (track(1, 0, 1000, (1, 0)),), SectorAddress(1000))
    source = NoEarlierPositions(truth)
    if detect_first:
        source.layout = discover_layout(
            source, CancellationToken(), include_indices=False
        ).layout
        assert source.layout.tracks[0].pregap_known
    result = detect_first_pregap(source, CancellationToken())
    assert result.layout.toc_hash == source.layout.toc_hash
    assert not result.layout.tracks[0].pregap_known
    assert not result.reached_limit and result.reason


def test_exhausted_calibration_cannot_confirm_an_empty_pregap() -> None:
    truth = DiscLayout(
        "one-track", (track(1, 0, 1000, (0, -150), (1, 0)),), SectorAddress(1000)
    )
    source = QDisc(truth)
    source.layout = replace(
        truth, tracks=(replace(truth.tracks[0], indices=truth.tracks[0].indices[1:]),)
    )
    assert source.layout.tracks[0].pregap_known

    result = detect_first_pregap(
        source, CancellationToken(), policy=DiscoveryPolicy(max_queries=1)
    )
    assert not result.layout.tracks[0].pregap_known
    assert result.layout.toc_hash == truth.toc_hash
    assert not result.reached_limit
    assert "limit" in result.reason


@pytest.mark.parametrize(
    "code", [DeviceErrorCode.OUT_OF_RANGE, DeviceErrorCode.UNSUPPORTED]
)
def test_unavailable_calibration_window_keeps_exact_partial_negative_coverage(
    code: DeviceErrorCode,
) -> None:
    class PartialDisc(QDisc):
        def read_subchannel(
            self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
        ) -> bytes:
            cancel.check()
            assert count == 1
            if start < -5:
                raise DeviceError(code, "Before readable area")
            return self.packet(start)

    truth = DiscLayout(
        "partial", (track(1, 0, 1000, (0, -150), (1, 0)),), SectorAddress(1000)
    )
    source = PartialDisc(truth)
    source.layout = replace(
        truth, tracks=(replace(truth.tracks[0], indices=truth.tracks[0].indices[1:]),)
    )
    result = detect_first_pregap(source, CancellationToken())
    assert not result.reached_limit and result.reason
    assert result.layout.tracks[0].pregap_start == -5


@pytest.mark.parametrize(
    "mode", [OutputMode.TRACKS, OutputMode.IMAGE, OutputMode.INDICES]
)
def test_extending_htoa_changes_output_only(tmp_path: Path, mode: OutputMode) -> None:
    layout = album_by_key("quick").layout
    first = layout.tracks[0]
    extended = replace(
        layout,
        tracks=(
            replace(
                first, indices=(TrackIndex(0, SectorAddress(-150)), *first.indices[1:])
            ),
            *layout.tracks[1:],
        ),
    )
    assert disc_id(extended) == disc_id(layout)
    assert disc_geometry(extended) == disc_geometry(layout)
    drive = DriveInfo("test", "Test", True)
    settings = ExtractionSettings(gap_policy=GapPolicy.NEXT)
    plans = [
        make_plan(
            drive,
            item,
            [t.number for t in item.tracks],
            {},
            tmp_path,
            settings,
            output_mode=mode,
        )
        for item in (layout, extended)
    ]
    assert [t.audio.verification for t in plans[0].tracks] == [
        t.audio.verification for t in plans[1].tracks
    ]
    assert plans[1].output.files[0].spans[0].source.start == -150 * 588


def symbols(start: int, count: int) -> bytes:
    return b"".join(
        bytes((sector & 255,)) * 96 for sector in range(start, start + count)
    )


def read_cd_range(cdb: bytes) -> tuple[int, int]:
    """The start and sector count of a READ CD or READ CD MSF command."""
    assert cdb[1] == cdb[9] == 0 and cdb[10] == 1
    if cdb[0] == 0xBE:
        return int.from_bytes(cdb[2:6], "big"), int.from_bytes(cdb[6:9], "big")

    assert cdb[0] == 0xB9

    def frames(m: int, s: int, f: int) -> int:
        return (m * 60 + s) * 75 + f - 150

    start = frames(*cdb[3:6])
    return start, frames(*cdb[6:9]) - start


class LinuxQ(LinuxHarness):
    def ioctl(self, fd: int, code: int, argument: int | bytearray) -> int:
        if code == SG_IO and isinstance(argument, bytearray):
            request = SgRequest.from_buffer(argument)
            cdb = ctypes.string_at(request.command, request.command_length)
            if cdb[0] in (0xBE, 0xB9):
                self.commands.append(cdb)
                start, count = read_cd_range(cdb)
                raw = symbols(start, count)
                assert request.data_length == len(raw)
                ctypes.memmove(request.data, raw, len(raw))
                return 0
        return super().ioctl(fd, code, argument)


class WindowsQ(WindowsEdges):
    def control(
        self,
        handle: int,
        command: int,
        payload: bytes,
        capacity: int,
        *,
        alignment: int = 1,
    ) -> bytes:
        if command != SCSI_PASS_THROUGH:
            return super().control(
                handle, command, payload, capacity, alignment=alignment
            )
        response = bytearray(payload)
        request = ScsiPassThrough.from_buffer(response)
        cdb = bytes(request.command[: request.command_length])
        self.commands.append(cdb)
        start, count = read_cd_range(cdb)
        raw = symbols(start, count)
        assert request.data_length == len(raw)
        assert request.data_offset % alignment == 0
        response[request.data_offset : request.data_offset + len(raw)] = raw
        request.sense_length = 0
        request.data_length -= int(self.short)
        return bytes(response)


@pytest.mark.parametrize("factory", [LinuxQ, WindowsQ])
def test_native_q_commands_split_at_zero_and_read_the_pregap_by_msf(
    factory: type[LinuxQ] | type[WindowsQ],
) -> None:
    fixture = factory()
    if isinstance(fixture, LinuxQ):
        reader = fixture.open(fixture.devices[0])
    else:
        reader = fixture.open(fixture.devices[0])
    raw = reader.subchannel(SectorAddress(-2), SectorCount(4), CancellationToken())
    assert raw == symbols(-2, 4)
    # Drives refuse negative READ CD addresses, so the pregap is read by MSF.
    commands = [c for c in fixture.commands if c[0] in (0xBE, 0xB9)]
    assert [c[0] for c in commands] == [0xB9, 0xBE]
    assert [read_cd_range(c) for c in commands] == [(-2, 2), (0, 2)]
    reader.close()


def test_windows_negative_q_still_rejects_short_transfers() -> None:
    fixture = WindowsQ()
    fixture.short = True
    reader = fixture.open(fixture.devices[0])
    with pytest.raises(DeviceError) as caught:
        reader.subchannel(SectorAddress(-1), SectorCount(1), CancellationToken())
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE
    reader.close()


def test_apple_q_wraps_sector_before_multiplying_by_selected_area_size() -> None:
    seen = []

    def ioctl(_fd: int, code: int, payload: bytearray) -> None:
        assert code == READ_CD
        request = ReadRequest.from_buffer(payload)
        assert request.offset % 2448 == 0 and request.buffer_length % 2448 == 0
        unsigned = request.offset // 2448
        start = unsigned - 0x100000000 if unsigned >= 0x80000000 else unsigned
        count = request.buffer_length // 2448
        seen.append((start, count))
        assert request.sector_area == 0xF9 and request.sector_type == 0
        raw = b"".join(
            b"\xee" * 2352 + symbols(sector, 1)
            for sector in range(start, start + count)
        )
        ctypes.memmove(request.buffer, raw, len(raw))

    reader = MacCD(42, ioctl)
    raw = reader.subchannel(SectorAddress(-2), SectorCount(4), CancellationToken())
    assert raw == symbols(-2, 4)
    assert seen == [(-2, 2), (0, 2)]
