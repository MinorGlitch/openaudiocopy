"""Partial discovery can satisfy an extraction; no open boundary stops it."""

import random
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot
from support.audio import read_wave
from support.encoding import decode
from support.jobs import wait_for_completion
from support.oracles.processing import reference_fade
from support.scripted_drive import ScriptedBackend, full_toc
from support.windows import library_window, use_backend

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.layout.discovery import LayoutDiscoveryResult, LayoutIssue
from openaudiocopy.core.models.disc import TrackIndex
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.drive import HardwareSession
from openaudiocopy.ui.state import GapHandling
from openaudiocopy.ui.workflows.layout_discovery import LayoutDiscoveryDialog


@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("outcome", ["ready", "missing-data", "needs-audio-gap"])
def test_catalog_continues_when_its_own_layout_requirements_are_met(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    compressed: bool,
    outcome: str,
) -> None:
    # Where the data pregap stays open, the data track lies more than two
    # seconds after the second track begins, so audio remains of that track
    # when the data boundary is assumed.
    data_start = 160 if outcome == "missing-data" else 6
    backend = ScriptedBackend()
    backend.raw = random.Random(93474).randbytes((data_start + 2) * 2352)
    backend.snapshot = replace(
        backend.snapshot,
        toc=full_toc(
            ((1, 0, False), (2, 3, False), (3, data_start, True)),
            lead_out=data_start + 2,
        ),
    )
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    window = library_window(qtbot, tmp_path)
    controller = window.controller
    controller.settings.update(
        {
            "drive/extraction/mode": "burst",
            "drive/offset/accuraterip": False,
            "verification/ctdb": False,
            "verification/online": False,
            "general/show_status": False,
        },
    )
    use_backend(controller, backend)
    controller.load_drive(drive)
    if outcome == "needs-audio-gap":
        controller.gap_handling = GapHandling.NEXT
    window.show()
    stages: list[str] = []

    def discover(
        session: HardwareSession,
        cancel: CancellationToken,
        **_kwargs: object,
    ) -> LayoutDiscoveryResult:
        session.check_media(cancel)
        stages.append("discover")
        first, second, data = session.layout.tracks
        second = replace(second, pregap_known=True)
        if outcome != "missing-data":
            data = replace(
                data,
                pregap_known=True,
                indices=(
                    TrackIndex(0, SectorAddress(5)),
                    TrackIndex(1, SectorAddress(6)),
                ),
            )
        return LayoutDiscoveryResult(
            layout=replace(session.layout, tracks=(first, second, data)),
            issues=(LayoutIssue(1, "Optional first audio pregap remains unknown"),),
        )

    def choose(*_args: object) -> str:
        assert stages == ["discover"]
        assert all(connection.closed for connection in backend.connections)
        stages.append("choose")
        return str(tmp_path)

    monkeypatch.setattr("openaudiocopy.application.layout.detect_layout", discover)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", choose)
    # The progress window closes when the run ends; the engine reports it.
    finished: list[JobResult] = []
    plans: list[ExtractionPlan] = []
    controller.engine.completed.connect(finished.append)
    controller.engine.prepared.connect(plans.append)
    try:
        controller.execute("catalog_compressed" if compressed else "catalog_wav")
        discovery = window.active_dialog
        assert isinstance(discovery, LayoutDiscoveryDialog)
        assert not discovery.include_indices
        qtbot.waitUntil(lambda: window.active_dialog is not discovery)
        qtbot.wait(30)  # Let the queued continuation run, if eligible.
        updated = controller.audio_drive
        assert updated is not None
        first = updated.layout.tracks[0]
        if outcome == "needs-audio-gap":
            # The open audio gap does not stop the extraction: the track is
            # treated as having none.
            assert first.gap_assumed and first.pregap_start == first.start
            assert "no gap" in window.profiles.notice.text()
        else:
            assert not first.pregap_known

        data = updated.layout.tracks[2]
        if outcome == "missing-data":
            # The open data pregap does not stop the extraction either. It
            # stays unknown, and the audio before it ends at the assumed
            # data boundary.
            assert data.data_boundary_assumed and not data.pregap_known
            assert "data track 03" in window.profiles.notice.text()
            assert updated.layout.audio_regions() == ((0, data_start - 150),)
        else:
            assert data.pregap_known and not data.data_boundary_assumed

        assert stages == ["discover", "choose"]
        wait_for_completion(qtbot, finished)
        result = finished[0]
        assert result and result.phase == JobPhase.COMPLETED, result
        assert len(result.outputs) == 2
        assumed = [w for w in result.warnings if "data track 03" in w]
        assert len(assumed) == (2 if outcome == "missing-data" else 0)
        for file, output in zip(plans[-1].output.files, result.outputs, strict=True):
            raw = b"".join(
                backend.raw[span.source.start * 4 : span.source.end * 4]
                for span in file.spans
            )
            expected = reference_fade(raw, 88200, 88200)
            actual = decode(output.path) if compressed else read_wave(output.path)
            assert actual == expected
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())
