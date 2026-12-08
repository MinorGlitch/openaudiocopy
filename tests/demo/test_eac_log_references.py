"""Frozen EAC-format logs of virtual-disc rips, one for each of EAC's report arms.

Each rip runs in the virtual workspace through the application's task catalog.
Only the run's timestamps and read durations are fixed before rendering; every
other line comes from the rip itself. See fixtures/eac_logs/README.md.
"""

import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from support.virtual_rips import REFERENCE_CASES, frozen_clock

from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.report import result_text

FIXTURES = Path(__file__).with_name("fixtures") / "eac_logs"


@pytest.fixture
def utc(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Render the frozen completion time in UTC, whatever the host's zone."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def _compatible(result: JobResult) -> JobResult:
    assert result.details is not None
    return replace(result, details=replace(result.details, eac_log_compatibility=True))


@pytest.mark.skipif(
    not hasattr(time, "tzset"), reason="the frozen logs need the zone set to UTC"
)
@pytest.mark.usefixtures("utc")
@pytest.mark.parametrize("name", REFERENCE_CASES)
def test_virtual_rip_log_matches_its_frozen_reference(
    tmp_path: Path, name: str
) -> None:
    rip = REFERENCE_CASES[name].rip(tmp_path)
    assert rip.result.phase == JobPhase.COMPLETED, rip.result.failure

    result = frozen_clock(rip.result)
    assert result_text(result) == (FIXTURES / f"{name}.log").read_text()
    assert (
        result_text(_compatible(result)) == (FIXTURES / f"{name}-eac.log").read_text()
    )

    # The published log is the same report with the run's own clock.
    assert rip.result.log_path is not None
    assert read_report(rip.result.log_path) == result_text(rip.result)


@pytest.mark.parametrize("name", REFERENCE_CASES)
def test_compatibility_reference_differs_only_where_eac_names_itself(
    name: str,
) -> None:
    normal = (FIXTURES / f"{name}.log").read_text().splitlines()
    compatible = (FIXTURES / f"{name}-eac.log").read_text().splitlines()

    assert normal[0].startswith("OpenAudioCopy ")
    assert compatible[0] == "Exact Audio Copy V1.8 from 15. July 2024"
    assert normal[2].replace("OpenAudioCopy", "EAC", 1) == compatible[2]

    # The body is identical; the CTDB section only changes its heading, and
    # the OpenAudioCopy section exists in normal logs only.
    end = compatible.index("End of status report")
    assert normal[3 : end + 1] == compatible[3 : end + 1]
    assert "---- OpenAudioCopy" not in compatible
    native = (
        normal.index("---- OpenAudioCopy") - 1
        if "---- OpenAudioCopy" in normal
        else len(normal) - 2
    )
    renamed = [
        line.replace("---- CUETools DB verification", "---- CUETools DB Plugin V2.2.6")
        for line in normal[end + 1 : native]
    ]
    assert renamed == compatible[end + 1 : -2]
