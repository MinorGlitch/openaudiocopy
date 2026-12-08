"""Qt receives each settled batch once; connected outputs settle together."""

from pathlib import Path
from threading import Event

import pytest
from pytestqt.qtbot import QtBot
from support.indexed_disc import interval
from support.jobs import wait_for_job

from openaudiocopy.core.jobs.model import JobPhase, PassStatus
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import (
    GeneratedPcm,
    VirtualDrive,
    demonstration_drive,
)
from openaudiocopy.ui.engine_bridge import EngineBridge
from openaudiocopy.ui.extraction_context import ExtractionContext
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog


class PausedSecondTrack:
    def __init__(self, boundary: int) -> None:
        self.boundary = boundary
        self.entered = Event()
        self.release = Event()
        self.source = GeneratedPcm()

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        # Offset checks may read a few neighboring sectors before a track's
        # result is ready. Pause the next track's full extraction packets.
        if start >= self.boundary and count > 6 * 588 and not self.release.is_set():
            self.entered.set()
            if not self.release.wait(10):
                raise ValueError("Timed out waiting to release the next track")
        return self.source.read(start, count)


def status_lines(dialog: EngineExtractionDialog) -> list[str]:
    return [dialog.status.item(i).text() for i in range(dialog.status.count())]


# Every operation with track files, then each other arrangement once, alternating
# between a test-only operation, which writes no audio, and operations that do.
OPERATIONS_AND_ARRANGEMENTS = (
    *((operation, OutputMode.TRACKS) for operation in ExtractionOperation),
    (ExtractionOperation.COPY, OutputMode.IMAGE),
    (ExtractionOperation.TEST, OutputMode.RANGE),
    (ExtractionOperation.TEST_COPY, OutputMode.INDICES),
    (ExtractionOperation.TEST, OutputMode.CATALOG),
)


@pytest.mark.parametrize(("operation", "mode"), OPERATIONS_AND_ARRANGEMENTS)
def test_track_results_arrive_during_job_and_are_not_repeated_at_completion(
    qtbot: QtBot,
    tmp_path: Path,
    operation: ExtractionOperation,
    mode: OutputMode,
) -> None:
    layout = demonstration_drive(read_latency=0).layout
    source = PausedSecondTrack(layout.tracks[1].start * 588)
    drive = VirtualDrive(layout, source)
    plan = make_plan(
        drive.info,
        layout,
        [1, 2, 3],
        {},
        tmp_path,
        ExtractionSettings(use_ctdb=False),
        operation=operation,
        output_mode=mode,
        catalog=CatalogSettings(0, 9999, 0, 0) if mode == OutputMode.CATALOG else None,
        selection=interval(0, layout.lead_out) if mode == OutputMode.RANGE else None,
        accuraterip_file=Path(__file__).parent
        / "fixtures/accuraterip/virtual-disc.bin",
    )
    bridge = EngineBridge()
    dialog = EngineExtractionDialog(plan, ExtractionContext(drive=drive), bridge)
    bridge.setParent(dialog)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.start()

    try:
        qtbot.waitUntil(source.entered.is_set)
        first_kind = operation.passes[0]
        verification = (
            f"{first_kind.value} AccurateRip"
            if operation == ExtractionOperation.TEST_COPY
            else "AccurateRip"
        )
        scope = "Source " if mode == OutputMode.CATALOG else ""
        first_verification = f"Track 01: {scope}{verification} verified"
        connected = mode in (OutputMode.IMAGE, OutputMode.RANGE)
        if connected:
            assert first_verification not in status_lines(dialog)
        else:
            qtbot.waitUntil(lambda: first_verification in status_lines(dialog))
        if mode == OutputMode.TRACKS:
            qtbot.waitUntil(
                lambda: f"{first_kind.value} Track 02" in status_lines(dialog)
            )
        assert dialog.job_result is None and dialog.running and bridge.busy
        during = status_lines(dialog)
        assert any(
            line.startswith(f"Track 01: {scope}{first_kind.value} CRC ")
            for line in during
        ) == (not connected)
        assert not any(line.startswith("Track 02:") for line in during)
        if mode == OutputMode.TRACKS:
            assert during.index(first_verification) < during.index(
                f"{first_kind.value} Track 02"
            )

        source.release.set()
        wait_for_job(qtbot, dialog)
        result = dialog.job_result
        assert result is not None and result.phase == JobPhase.COMPLETED
        lines = status_lines(dialog)
        for track in result.tracks:
            for read in track.passes:
                assert read.status == PassStatus.COMPLETE and read.digest is not None
                assert lines.count(
                    f"Track {track.number:02d}: {scope}{read.kind.value} CRC "
                    f"{read.digest.crc32}"
                ) == (0 if mode == OutputMode.RANGE else 1)
                label = (
                    f"{read.kind.value} AccurateRip"
                    if operation == ExtractionOperation.TEST_COPY
                    else "AccurateRip"
                )
                assert (
                    lines.count(f"Track {track.number:02d}: {scope}{label} verified")
                    == 1
                )
            if operation == ExtractionOperation.TEST_COPY and mode != OutputMode.RANGE:
                assert lines.count(f"Track {track.number:02d}: Match") == 1
    finally:
        source.release.set()
        qtbot.waitUntil(lambda: not bridge.busy)
        bridge.cancel()
        qtbot.waitUntil(lambda: not bridge.busy)
        dialog.reject()
