"""A settled clean child must not hide continuing trouble in its sibling."""

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadBlock
from openaudiocopy.core.models.drive_speed import CD_RATE_KBPS
from openaudiocopy.core.models.recovery import RecoveryQuality
from openaudiocopy.core.models.units import SectorAddress, SectorCount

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
