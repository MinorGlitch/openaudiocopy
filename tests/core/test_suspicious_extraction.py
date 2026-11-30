"""Read damage is delivered and reported; it ends neither the pass nor the job."""

import struct
import wave
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    AudioDrive,
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadSession,
)
from openaudiocopy.core.jobs.control import ExtractionControl
from openaudiocopy.core.jobs.model import (
    JobPhase,
    JobResult,
    PassStatus,
    TrackStatus,
)
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, DriveInfo
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.read_policy import ReadPolicy
from openaudiocopy.core.models.recovery import (
    ReadMode,
    RecoveryQuality,
    RecoveryStatus,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive
from openaudiocopy.outputs.report import result_text

PCM = b"".join(
    struct.pack("<I", ((i + 1) * 0x9E3779B9) & 0xFFFFFFFF) for i in range(24 * 588)
)
LAYOUT = DiscLayout(
    "suspicious-extraction",
    (
        DiscTrack(1, SectorAddress(0), SectorAddress(12)),
        DiscTrack(2, SectorAddress(12), SectorAddress(24)),
    ),
    SectorAddress(24),
)

# Track 1 is read in four-sector blocks, twice each. No command that covers
# one of sectors 4 to 7, its second block, succeeds.
UNREADABLE_SECOND_BLOCK = range(4, 8)
ORDINARY_READS = 2
# Reading a block sector by sector ends after this many sectors in a row
# whose read fails.
UNREADABLE_READS = 3


class UnreadableSectors:
    """Fail every command that covers one of the given sectors."""

    def __init__(self, session: ReadSession, unreadable: range) -> None:
        self._session = session
        self._unreadable = unreadable

    @property
    def layout(self) -> DiscLayout:
        return self._session.layout

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        if start < self._unreadable.stop and self._unreadable.start < start + count:
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Unreadable sector")
        return self._session.read(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )


class UnreadableSectorsDrive:
    """A drive that cannot read some sectors of its disc.

    A `ReadFault` fails the command with a given ordinal, wherever that
    command reads. This damage belongs to the sectors instead, so it also
    meets the commands a reader issues once it reads them one at a time.
    """

    def __init__(self, drive: AudioDrive, unreadable: range) -> None:
        self._drive = drive
        self._unreadable = unreadable

    @property
    def info(self) -> DriveInfo:
        return self._drive.info

    @property
    def layout(self) -> DiscLayout:
        return self._drive.layout

    @contextmanager
    def open(
        self, media_id: str, *, cancel: CancellationToken | None = None
    ) -> Generator[ReadSession]:
        with self._drive.open(media_id, cancel=cancel) as session:
            yield UnreadableSectors(session, self._unreadable)


def sectors(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start * 588), SampleFramePosition(end * 588))


def disc(faults: tuple[ReadFault, ...] = ()) -> VirtualDrive:
    return VirtualDrive(LAYOUT, MemoryPcm(PCM), faults=faults)


def with_unreadable_second_block() -> UnreadableSectorsDrive:
    return UnreadableSectorsDrive(disc(), UNREADABLE_SECOND_BLOCK)


def extract(
    destination: Path,
    drive: AudioDrive,
    operation: ExtractionOperation,
    *,
    skip_errors: bool = False,
) -> JobResult:
    plan = make_plan(
        drive.info,
        LAYOUT,
        [1, 2],
        {},
        destination,
        ExtractionSettings(
            read_sectors=SectorCount(4),
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(quality=RecoveryQuality.LOW),
            use_accuraterip=False,
            use_ctdb=False,
            policy=ReadPolicy(skip_errors=skip_errors),
        ),
        operation=operation,
    )
    return ExtractionJob(plan, drive, ExtractionControl()).run()


def track_sections(result: JobResult) -> tuple[str, str]:
    first, second = result_text(result).split("\nTrack ")[1:3]
    return first, second


def read_wave(path: Path) -> bytes:
    with wave.open(str(path), "rb") as stream:
        return stream.readframes(stream.getnframes())


def test_unreadable_block_is_written_as_silence_and_later_audio_is_read(
    tmp_path: Path,
) -> None:
    result = extract(tmp_path, with_unreadable_second_block(), ExtractionOperation.COPY)

    assert result.phase == JobPhase.COMPLETED, result.failure
    damaged, clean = result.tracks
    assert damaged.status == clean.status == TrackStatus.WRITTEN
    assert [p.status for p in damaged.passes] == [PassStatus.COMPLETE]

    # The block fails its ordinary reads, so it is read sector by sector,
    # which ends at the third sector in a row that cannot be read. The third
    # block follows suspicious audio, so its commands repeat nothing of the
    # second and succeed like those of the first.
    failed_commands = ORDINARY_READS + UNREADABLE_READS
    assert damaged.recovery.status == RecoveryStatus.SUSPICIOUS
    assert damaged.recovery.read_errors == failed_commands
    assert damaged.recovery.read_commands == (
        ORDINARY_READS + failed_commands + ORDINARY_READS
    )
    assert damaged.recovery.reread_ranges == (sectors(4, 8),)
    assert damaged.recovery.suspicious_ranges == (sectors(4, 8),)
    assert clean.recovery.status == RecoveryStatus.CONSISTENT
    assert clean.recovery.read_commands == 6

    first, second = (output.path for output in result.outputs)
    assert read_wave(first) == (
        PCM[: 4 * 2352] + bytes(4 * 2352) + PCM[8 * 2352 : 12 * 2352]
    )
    assert read_wave(second) == PCM[12 * 2352 :]

    damaged_log, clean_log = track_sections(result)
    assert "     Suspicious position 0:00:00" in damaged_log.splitlines()
    assert "     Copy finished" in damaged_log.splitlines()
    assert "     Copy OK" not in damaged_log
    assert "     Copy OK" in clean_log.splitlines()
    assert "Suspicious position" not in clean_log
    assert "There were errors" in result_text(result)


def test_test_pass_with_an_unreadable_block_is_finished_not_ok(tmp_path: Path) -> None:
    result = extract(tmp_path, with_unreadable_second_block(), ExtractionOperation.TEST)

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert [p.status for p in result.tracks[0].passes] == [PassStatus.COMPLETE]
    assert result.tracks[0].recovery.suspicious_ranges == (sectors(4, 8),)
    assert not result.outputs

    damaged_log, clean_log = track_sections(result)
    assert "     Suspicious position 0:00:00" in damaged_log.splitlines()
    assert "     Test finished" in damaged_log.splitlines()
    assert "     Test OK" in clean_log.splitlines()
    assert "There were errors" in result_text(result)


@pytest.mark.parametrize("skip_errors", [False, True])
def test_skip_policy_abandons_a_track_whose_block_stays_suspicious(
    tmp_path: Path, skip_errors: bool
) -> None:
    # Frame 7 is wrong in the first ordinary read and in eight of the sixteen
    # rereads of the first block. No command fails, and no value has ten reads.
    faults = tuple(
        ReadFault(call, FaultKind.CORRUPT, corrupt_frames=(7,))
        for call in range(1, 19, 2)
    )
    result = extract(
        tmp_path, disc(faults), ExtractionOperation.COPY, skip_errors=skip_errors
    )

    assert result.phase == JobPhase.COMPLETED, result.failure
    damaged, clean = result.tracks
    assert clean.status == TrackStatus.WRITTEN
    assert read_wave(result.outputs[-1].path) == PCM[12 * 2352 :]

    if skip_errors:
        assert damaged.status == TrackStatus.SKIPPED
        assert [p.status for p in damaged.passes] == [PassStatus.SKIPPED]
        assert len(result.outputs) == 1
        assert any("Read or sync error" in warning for warning in result.warnings)
    else:
        assert damaged.status == TrackStatus.WRITTEN
        assert damaged.recovery.suspicious_ranges == (
            SampleRange(SampleFramePosition(7), SampleFramePosition(8)),
        )
        assert len(result.outputs) == 2
        delivered = read_wave(result.outputs[0].path)
        assert delivered[:28] == PCM[:28]
        assert delivered[32:] == PCM[32 : 12 * 2352]
