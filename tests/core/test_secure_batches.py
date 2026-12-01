"""Secure stream batches fit one command and keep corrected audio and padding."""

import struct
from dataclasses import replace
from pathlib import Path

import pytest
from small_disc import RecordingSession

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import PassResult, PassStatus
from openaudiocopy.core.jobs.reading import AcquisitionSession, read_pass
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import (
    ReadMode,
    RecoveryStatus,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.accuraterip.service import AccurateRipVerifier
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive

PCM = b"".join(
    struct.pack("<I", ((index + 1) * 0x9E3779B9) & 0xFFFFFFFF)
    for index in range(150 * 588)
)
LAYOUT = DiscLayout(
    "secure-batch-fixture",
    (
        DiscTrack(1, SectorAddress(0), SectorAddress(10)),
        DiscTrack(2, SectorAddress(10), SectorAddress(134)),
        DiscTrack(3, SectorAddress(134), SectorAddress(150)),
    ),
    SectorAddress(150),
)


class CollectedAudio:
    def __init__(self) -> None:
        self.pcm = bytearray()

    def write(self, pcm: bytes) -> int:
        self.pcm.extend(pcm)
        return len(pcm)


def read_fixture(
    destination: Path,
    settings: ExtractionSettings,
    *,
    track_number: int = 2,
    maximum: int = 64,
) -> tuple[bytes, PassResult, list[tuple[int, int]]]:
    source = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    info = replace(source.info, max_read_sectors=SectorCount(maximum))
    plan = make_plan(info, LAYOUT, [track_number], {}, destination, settings)
    output = CollectedAudio()
    results: list[PassResult] = []

    with source.open(LAYOUT.media_id) as session:
        transport = RecordingSession(session)
        read_pass(
            AcquisitionSession(transport),
            plan,
            plan.tracks[0],
            ReadPass.COPY,
            output,
            AccurateRipVerifier(LAYOUT, None, enabled=False),
            CancellationToken(),
            lambda frames: None,
            lambda progress: None,
            results.append,
        )

    assert results[-1].status == PassStatus.COMPLETE
    assert results[-1].nonfresh_commands == 0
    return bytes(output.pcm), results[-1], transport.requests


@pytest.mark.parametrize(
    ("requested", "maximum", "payload"),
    # A block holds at most twenty sectors, the requested read size, or what
    # one command carries beside the two repeated sectors.
    [(64, 64, 20), (16, 64, 16), (64, 16, 14), (20, 21, 19)],
)
def test_stream_batches_leave_room_for_the_preceding_overlap(
    tmp_path: Path, requested: int, maximum: int, payload: int
) -> None:
    settings = ExtractionSettings(
        read_sectors=SectorCount(requested),
        use_accuraterip=False,
        read_mode=ReadMode.SECURE,
        secure=SecureSettings(align_reads=False),
    )
    audio, result, requests = read_fixture(tmp_path, settings, maximum=maximum)

    # Track 2 holds sectors 10 to 134. Every block is read twice; each block
    # after the first also repeats the two sectors delivered before it.
    expected = []
    for start in range(10, 134, payload):
        count = min(payload, 134 - start)
        lead = 0 if start == 10 else 2
        expected += [(start - lead, count + lead)] * 2

    assert audio == PCM[10 * 2352 : 134 * 2352]
    assert requests == expected
    assert result.read_commands == result.recovery.read_commands == len(expected)
    assert result.recovery.status == RecoveryStatus.CONSISTENT
    assert all(count <= maximum for _, count in requests)


@pytest.mark.parametrize(
    ("requested", "maximum", "payload"),
    # An aligned command also carries two guard sectors before its audio and
    # up to three after it.
    [(64, 64, 20), (16, 64, 16), (64, 16, 9), (20, 21, 14)],
)
def test_aligned_batches_leave_room_for_guard_sectors(
    tmp_path: Path, requested: int, maximum: int, payload: int
) -> None:
    settings = ExtractionSettings(
        read_sectors=SectorCount(requested),
        use_accuraterip=False,
        read_mode=ReadMode.SECURE,
        secure=SecureSettings(align_reads=True),
    )
    audio, result, requests = read_fixture(tmp_path, settings, maximum=maximum)

    # Track 2 holds sectors 10 to 134. Its first block takes a position from
    # seventeen commands that read three sectors beyond it. Every block is
    # then read twice, with two guard sectors at either end; each block
    # after the first also repeats the two sectors delivered before it.
    expected = [(8, payload + 5)] * 17 + [(8, payload + 4)] * 2
    for start in range(10 + payload, 134, payload):
        count = min(payload, 134 - start)
        expected += [(start - 4, count + 6)] * 2

    assert audio == PCM[10 * 2352 : 134 * 2352]
    assert requests == expected
    assert result.read_commands == result.recovery.read_commands == len(expected)
    assert result.recovery.status == RecoveryStatus.CONSISTENT
    assert all(count <= maximum for _, count in requests)


@pytest.mark.parametrize(("track", "offset"), [(1, -47), (2, 47), (3, 47)])
@pytest.mark.parametrize("align", [False, True])
def test_large_batches_preserve_corrected_audio_and_boundary_padding(
    tmp_path: Path, track: int, offset: int, align: bool
) -> None:
    settings = ExtractionSettings(
        read_offset_frames=SampleFrameOffset(offset),
        use_accuraterip=False,
        missing_samples=MissingSamples.PAD_SILENCE,
        read_mode=ReadMode.SECURE,
        secure=SecureSettings(align_reads=align),
    )
    audio, result, requests = read_fixture(tmp_path, settings, track_number=track)
    source = LAYOUT.tracks[track - 1]
    first = source.start * 588 + offset
    last = source.end * 588 + offset
    expected = (
        bytes(max(0, -first) * 4)
        + PCM[max(0, first) * 4 : min(len(PCM) // 4, last) * 4]
        + bytes(max(0, last - len(PCM) // 4) * 4)
    )

    assert audio == expected
    assert sum(value.frames for value in result.missing_ranges) == (
        47 if track in (1, 3) else 0
    )
    assert all(start >= 0 and start + count <= 150 for start, count in requests)
    assert all(count <= 64 for _, count in requests)
