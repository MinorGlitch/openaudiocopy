"""Independent native-to-session edge-reading verification."""

import ctypes
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from hardware.metadata_fakes import MacOSMetadataHarness

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.macos.ioctl import READ_CD, ReadRequest
from openaudiocopy.devices.hardware.session import HardwareSession


class MacEdges(MacOSMetadataHarness):
    def __init__(self) -> None:
        super().__init__()
        self.reads: list[tuple[int, int]] = []
        self.after_read: Callable[[], None] = lambda: None
        self.short = False

    def ioctl(self, fd: int, command: int, payload: bytearray) -> None:
        if command != READ_CD:
            super().ioctl(fd, command, payload)
            return

        request = ReadRequest.from_buffer(payload)
        stride = 2646 if request.sector_area == 0x12 else 2352
        lba = request.offset // stride
        signed = lba if lba < 0x80000000 else lba - 0x100000000
        count = request.buffer_length // stride
        self.reads.append((signed, count))
        data = b"".join(
            (address & 0xFFFFFFFF).to_bytes(4, "little") * 588
            + (bytes(294) if stride == 2646 else b"")
            for address in range(signed, signed + count)
        )
        ctypes.memmove(request.buffer, data, len(data))
        if self.short:
            request.buffer_length -= 1
        self.after_read()


@pytest.mark.parametrize("address", [-1, 8])
@pytest.mark.parametrize("c2", [False, True])
def test_macos_connection_forwards_edge_reads(
    monkeypatch: pytest.MonkeyPatch,
    address: int,
    c2: bool,
) -> None:
    monkeypatch.setattr(
        "openaudiocopy.devices.hardware.macos.ioctl.os",
        SimpleNamespace(close=lambda _: None),
    )
    fixture = MacEdges()
    token = CancellationToken()
    service = HardwareService(fixture.backend)
    drive = service.load(fixture.devices[0].identifier, token)
    with drive.inspect(token) as session:
        assert isinstance(session, HardwareSession)
        block = session.read_edge(SectorAddress(address), SectorCount(1), token, c2=c2)
    assert fixture.reads == [(address, 1)]
    assert block.pcm == (address & 0xFFFFFFFF).to_bytes(4, "little") * 588
    assert not block.fresh
    assert block.c2_masks == (bytes(588) if c2 else None)


@pytest.mark.parametrize("platform", ["linux", "windows", "macos"])
def test_known_negative_pregap_uses_native_signed_command(
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
) -> None:
    from dataclasses import replace

    from openaudiocopy.core.models.disc import TrackIndex

    from .test_native import LinuxEdges, WindowsEdges

    monkeypatch.setattr(
        "openaudiocopy.devices.hardware.macos.ioctl.os",
        SimpleNamespace(close=lambda _: None),
    )
    if platform == "linux":
        fixture = LinuxEdges()
    elif platform == "windows":
        fixture = WindowsEdges()
    else:
        fixture = MacEdges()
    token = CancellationToken()
    service = HardwareService(fixture.backend)
    drive = service.load(fixture.devices[0].identifier, token)
    first, second = drive.layout.tracks
    first = replace(
        first,
        pregap_known=True,
        indices=(TrackIndex(0, SectorAddress(-1)), TrackIndex(1, first.start)),
    )
    drive = drive.with_layout(replace(drive.layout, tracks=(first, second)))
    with drive.open(drive.layout.media_id) as session:
        block = session.read(SectorAddress(-1), SectorCount(2), token)
    expected = b"\xff" * 2352 + bytes(2352)
    assert block.pcm == expected


def test_cache_displacement_handles_known_negative_program_audio() -> None:
    from dataclasses import replace

    from openaudiocopy.core.models.disc import TrackIndex
    from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule

    from .test_native import LinuxEdges

    fixture = LinuxEdges()
    token = CancellationToken()
    service = HardwareService(fixture.backend)
    drive = service.load(fixture.devices[0].identifier, token)
    first, second = drive.layout.tracks
    first = replace(
        first,
        pregap_known=True,
        indices=(TrackIndex(0, SectorAddress(-1)), TrackIndex(1, first.start)),
    )
    drive = drive.with_layout(replace(drive.layout, tracks=(first, second)))
    drive = drive.with_cache_rule(
        CacheRule(CacheMethod.DISPLACE, eviction_sectors=SectorCount(8))
    )
    with drive.open(drive.layout.media_id) as session:
        block = session.read(SectorAddress(7), SectorCount(1), token, bypass_cache=True)
    assert block.pcm == (7).to_bytes(4, "little") * 588
    assert block.fresh


@pytest.mark.parametrize("fault", ["cancel", "media_change", "short"])
def test_macos_edge_transfer_never_hides_lifetime_or_length_errors(
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    monkeypatch.setattr(
        "openaudiocopy.devices.hardware.macos.ioctl.os",
        SimpleNamespace(close=lambda _: None),
    )
    fixture = MacEdges()
    token = CancellationToken()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    if fault == "cancel":
        fixture.after_read = token.cancel
    elif fault == "media_change":
        fixture.after_read = fixture.change_media
    else:
        fixture.short = True
    with drive.open(drive.layout.media_id) as session:
        assert isinstance(session, HardwareSession)
        if fault == "cancel":
            with pytest.raises(JobCancelled):
                session.read_edge(SectorAddress(-1), SectorCount(1), token)
        else:
            with pytest.raises(DeviceError) as caught:
                session.read_edge(SectorAddress(-1), SectorCount(1), token)
            expected = (
                DeviceErrorCode.MEDIA_CHANGED
                if fault == "media_change"
                else DeviceErrorCode.READ_FAILED
            )
            assert caught.value.code == expected


@pytest.mark.parametrize("correction", [-47, 47])
def test_macos_secure_job_recovers_edge_frames_without_padding(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    correction: int,
) -> None:
    import wave

    from openaudiocopy.core.jobs.model import JobPhase
    from openaudiocopy.core.jobs.runner import ExtractionJob
    from openaudiocopy.core.models.audio import MissingSamples
    from openaudiocopy.core.models.edges import EdgeStatus
    from openaudiocopy.core.models.operation import ExtractionOperation
    from openaudiocopy.core.models.recovery import ReadMode, SecureSettings
    from openaudiocopy.core.models.units import SampleFrameOffset
    from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
    from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule

    monkeypatch.setattr(
        "openaudiocopy.devices.hardware.macos.ioctl.os",
        SimpleNamespace(close=lambda _: None),
    )
    fixture = MacEdges()
    token = CancellationToken()
    drive = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    secure = SecureSettings(align_reads=False, bypass_cache=False)
    drive = drive.with_read_features(CacheRule(CacheMethod.UNCACHED), secure)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            overread=True,
            read_offset_frames=SampleFrameOffset(correction),
            missing_samples=MissingSamples.PAD_SILENCE,
            use_accuraterip=False,
            read_mode=ReadMode.SECURE,
            secure=secure,
        ),
        operation=ExtractionOperation.TEST_COPY,
    )
    result = ExtractionJob(plan, drive, token).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    edge_track = result.tracks[0 if correction < 0 else -1]
    assert all(
        read.edges[0].status == EdgeStatus.READABLE for read in edge_track.passes
    )
    assert all(
        not read.missing_ranges for track in result.tracks for read in track.passes
    )
    assert any(
        start < 0 if correction < 0 else start + count > 8
        for start, count in fixture.reads
    )
    actual = bytearray()
    for track in result.tracks:
        assert track.output is not None
        with wave.open(str(track.output), "rb") as stream:
            actual.extend(stream.readframes(stream.getnframes()))
    expected = b"".join(
        (((frame + correction) // 588) & 0xFFFFFFFF).to_bytes(4, "little")
        for frame in range(8 * 588)
    )
    assert actual == expected
