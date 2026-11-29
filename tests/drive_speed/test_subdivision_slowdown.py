"""Recovery speed trials across subdivisions and grouped acquisitions."""

from collections.abc import Callable
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadRequest,
)
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.drive_speed import CD_RATE_KBPS, SpeedSettings
from openaudiocopy.core.models.recovery import (
    RecoveryProgress,
    RecoveryQuality,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SECTOR_BYTES,
    SampleRange,
    SectorAddress,
    SectorCount,
    sector_position,
)

from . import policy_benchmark as benchmark


class OneFailedCommand(benchmark.FixtureSession):
    target_reads = 0

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        block = super().read(
            start,
            count,
            cancel,
            bypass_cache=bypass_cache,
            c2=c2,
        )
        if start <= self.case.bad_sectors[0] < start + count:
            self.target_reads += 1
            if self.target_reads == 6:
                raise DeviceError(
                    DeviceErrorCode.READ_FAILED,
                    "A transient command failure divides the pending read",
                )
        return block


def test_clean_child_does_not_stop_slowdown_for_unresolved_sibling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = benchmark.Case(
        name="subdivided_paired_fault",
        fault="paired",
        sectors=24,
        bad_sectors=(14,),
        cutoff=2 * CD_RATE_KBPS,
        quality=RecoveryQuality.HIGH,
        packet_sectors=16,
    )
    monkeypatch.setattr(benchmark, "FixtureSession", OneFailedCommand)

    result = benchmark.run_case(case, "adaptive")

    assert result.read_errors == 1
    assert result.complete, result.json()
    assert result.exact_delivered_pcm
    assert result.maximum_attempts <= case.quality.attempts
    assert any(rate <= case.cutoff for rate in result.recovery_rates)


class GroupedSession(benchmark.FixtureSession):
    group_read_limit = 8
    groups = 0

    def read_group(
        self,
        requests: tuple[ReadRequest, ...],
        cancel: CancellationToken,
        *,
        before_read: Callable[[int], None],
        received: Callable[[int, ReadBlock], None],
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> None:
        self.groups += 1
        acquisition_id = self.read_commands + 1
        for index, request in enumerate(requests):
            before_read(index)
            block = self.read(
                request.start, request.count, cancel, bypass_cache=bypass_cache, c2=c2
            )
            received(index, replace(block, acquisition_id=acquisition_id))


@pytest.mark.parametrize("bad_sector", [23, 31])
def test_late_group_member_retries_at_lower_speed_within_original_allowance(
    bad_sector: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = benchmark.Case(
        name="late_group_failure",
        fault="read_error",
        sectors=80,
        bad_sectors=(bad_sector,),
        cutoff=4 * CD_RATE_KBPS,
        quality=RecoveryQuality.LOW,
    )
    session = GroupedSession(case, benchmark.DEFAULT_TIMING)
    monkeypatch.setattr(
        session, "allowed_read_speeds", (None, 8 * CD_RATE_KBPS, case.cutoff)
    )
    token = CancellationToken()
    control = DriveControl(
        session, SpeedSettings(reduce_speed=True), lambda _: None, clock=session.clock
    )
    control.prepare(token)
    progress: list[RecoveryProgress] = []
    reader = SecureReader(
        session,
        session.info,
        SampleRange(
            sector_position(SectorAddress(0)),
            sector_position(SectorAddress(case.sectors)),
        ),
        SecureSettings(quality=case.quality, align_reads=False, bypass_cache=False),
        progress.append,
        block_sectors=SectorCount(8),
        can_reduce_speed=control.can_reduce_speed,
        observe=lambda value: control.observe(value, token),
        clock=session.clock,
    )

    block = reader.read(SectorAddress(12), SectorCount(24), token)

    assert session.groups > 0
    assert block.pcm == session.pcm[12 * SECTOR_BYTES : 36 * SECTOR_BYTES]
    attempts_by_owner = [
        max(
            p.attempt
            for p in progress
            if start <= p.source.start // FRAMES_PER_SECTOR < start + 8
        )
        for start in (12, 20, 28)
    ]
    assert max(attempts_by_owner) <= case.quality.attempts
    assert sum(attempts_by_owner) == session.read_commands == reader.report.attempts
