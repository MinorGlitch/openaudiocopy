"""Independent probes of the effective extraction settings in human reports."""

from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import VirtualDrive, _VirtualSession
from openaudiocopy.outputs.report_header import header_lines
from outputs.helpers import image_drive


@pytest.mark.parametrize(
    "operation,mode,supported,expected",
    [
        (ExtractionOperation.TEST, ReadMode.SEQUENTIAL, True, True),
        (ExtractionOperation.TEST_COPY, ReadMode.SEQUENTIAL, True, True),
        (ExtractionOperation.COPY, ReadMode.SEQUENTIAL, True, False),
        (ExtractionOperation.TEST_COPY, ReadMode.SEQUENTIAL, False, False),
        (ExtractionOperation.COPY, ReadMode.SECURE, True, True),
        (ExtractionOperation.COPY, ReadMode.SECURE, False, False),
    ],
)
def test_header_records_effective_cache_bypass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: ExtractionOperation,
    mode: ReadMode,
    supported: bool,
    expected: bool,
) -> None:
    original = _VirtualSession.read
    bypasses: list[bool] = []

    def read(
        session: _VirtualSession,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        bypasses.append(bypass_cache)
        return original(session, start, count, cancel, bypass_cache=bypass_cache, c2=c2)

    monkeypatch.setattr(_VirtualSession, "read", read)
    source = image_drive()
    drive = VirtualDrive(source.layout, source._source, supports_cache_bypass=supported)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, use_ctdb=False, read_mode=mode),
        operation=operation,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()

    assert result.phase == JobPhase.COMPLETED
    assert bypasses and set(bypasses) == {expected}
    fields = {
        label.strip(): value.strip()
        for line in header_lines(result)
        if ":" in line
        for label, value in [line.split(":", 1)]
    }
    if mode == ReadMode.SECURE:
        assert fields["Defeat audio cache"] == ("Yes" if expected else "No")
    else:
        assert "Defeat audio cache" not in fields
