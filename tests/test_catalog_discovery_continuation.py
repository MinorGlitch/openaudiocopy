"""Partial discovery can satisfy an extraction; only a data boundary stops it."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_catalog_extraction import reference_fade
from core.test_selected_extraction import read_wave
from encoding.helpers import decode
from hardware.fakes import FakeBackend, full_toc
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot
from test_layout_workflow import _window

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.layout.discovery import LayoutDiscoveryResult, LayoutIssue
from openaudiocopy.core.models.disc import TrackIndex
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.drive import HardwareSession
from openaudiocopy.ui.state import GapHandling
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog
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
    backend = FakeBackend()
    backend.snapshot = replace(
        backend.snapshot,
        toc=full_toc(((1, 0, False), (2, 3, False), (3, 6, True))),
    )
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    window = _window(qtbot, tmp_path)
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

        if outcome == "missing-data":
            assert stages == ["discover"]
            assert not controller.engine.busy
            assert "incomplete" in window.profiles.notice.text().lower()
            assert not list(tmp_path.rglob("*.wav"))
            assert not list(tmp_path.rglob("*.flac"))
            return

        assert stages == ["discover", "choose"]
        progress = window.active_dialog
        assert isinstance(progress, EngineExtractionDialog)
        qtbot.waitUntil(lambda: progress.job_result is not None, timeout=15000)
        result = progress.job_result
        assert result and result.phase == JobPhase.COMPLETED, result
        assert len(result.outputs) == 2
        for file, output in zip(
            progress.plan.output.files, result.outputs, strict=True
        ):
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
