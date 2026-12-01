"""Optional comparison audio cannot change extraction success or read agreement."""

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from support.accuraterip import RESPONSE, TOTAL, disc, pcm
from support.builders import plan_for

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadSession,
)
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive


class ContextFailure:
    def __init__(self, code: DeviceErrorCode | None, token: CancellationToken) -> None:
        self.code = code
        self.token = token
        self.reads: list[tuple[int, int]] = []
        self.source = MemoryPcm(pcm(0, TOTAL))

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        self.reads.append((start, count))
        if start < 20 * 588 and start + count > 19 * 588:
            if self.code is None:
                self.token.cancel()
            else:
                raise DeviceError(self.code, "Optional context could not be read")
        return self.source.read(start, count)


@pytest.mark.parametrize("mode", [ReadMode.SEQUENTIAL, ReadMode.SECURE])
@pytest.mark.parametrize(
    "code,expected",
    [
        (DeviceErrorCode.READ_FAILED, JobPhase.COMPLETED),
        (DeviceErrorCode.TIMEOUT, JobPhase.COMPLETED),
        (DeviceErrorCode.MEDIA_CHANGED, JobPhase.FAILED),
        (DeviceErrorCode.NO_MEDIA, JobPhase.FAILED),
        (DeviceErrorCode.DISCONNECTED, JobPhase.FAILED),
        (None, JobPhase.CANCELLED),
    ],
)
def test_optional_context_failure_keeps_lifecycle_errors(
    tmp_path: Path, mode: ReadMode, code: DeviceErrorCode | None, expected: JobPhase
) -> None:
    token = CancellationToken()
    source = ContextFailure(code, token)
    drive = VirtualDrive(disc().layout, source)
    database = tmp_path / "accuraterip.bin"
    database.write_bytes(RESPONSE)
    plan = make_plan(
        drive.info,
        drive.layout,
        [2],
        {},
        tmp_path,
        ExtractionSettings(read_mode=mode, read_sectors=SectorCount(1)),
        accuraterip_file=database,
    )
    result = ExtractionJob(plan, drive, token).run()
    assert result.phase == expected
    if expected == JobPhase.COMPLETED:
        assert len(result.outputs) == 1
        assert result.tracks[0].accuraterip.status == "Verified"
        search = result.tracks[0].accuraterip.pressings
        assert search is not None and not search.complete
        assert not result.tracks[0].passes[0].recovery.suspicious_ranges
    elif expected == JobPhase.FAILED:
        assert result.failure is not None and result.failure.code == code


def test_no_database_needs_no_extra_reads(tmp_path: Path) -> None:
    token = CancellationToken()
    source = ContextFailure(DeviceErrorCode.READ_FAILED, token)
    drive = VirtualDrive(disc().layout, source)
    plan = plan_for(drive, [2], tmp_path)
    result = ExtractionJob(plan, drive, token).run()
    assert result.phase == JobPhase.COMPLETED
    assert all(
        start >= 24 * 588 and start + count <= 48 * 588 for start, count in source.reads
    )


class CachedContext:
    def __init__(self, source: ReadSession) -> None:
        self.source = source

    @property
    def layout(self) -> DiscLayout:
        return self.source.layout

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        block = self.source.read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)
        if start + count <= 24 or start >= 48:
            return replace(block, fresh=False)
        return block


class CachedContextDrive(VirtualDrive):
    @contextmanager
    def open(
        self, media_id: str, *, cancel: CancellationToken | None = None
    ) -> Generator[ReadSession]:
        with super().open(media_id, cancel=cancel) as session:
            yield CachedContext(session)


def test_cached_context_cannot_downgrade_test_copy(tmp_path: Path) -> None:
    drive = CachedContextDrive(disc().layout, MemoryPcm(pcm(0, TOTAL)))
    database = tmp_path / "accuraterip.bin"
    database.write_bytes(RESPONSE)
    plan = make_plan(
        drive.info,
        drive.layout,
        [2],
        {},
        tmp_path,
        ExtractionSettings(read_sectors=SectorCount(1)),
        accuraterip_file=database,
        operation=ExtractionOperation.TEST_COPY,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED
    assert result.tracks[0].comparison == "Match"
    for read in result.tracks[0].passes:
        assert read.independent and read.nonfresh_commands == 0
        assert read.read_commands == 24
