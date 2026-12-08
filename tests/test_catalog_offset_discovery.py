"""Catalog commands discover corrected read boundaries before reading or padding."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot
from support.audio import read_wave
from support.encoding import decode
from support.jobs import wait_for_completion
from support.scripted_drive import ScriptedBackend, full_toc
from support.windows import library_window, use_backend

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.layout.discovery import LayoutDiscoveryResult, LayoutIssue
from openaudiocopy.core.models.disc import TrackIndex
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.drive import HardwareSession
from openaudiocopy.devices.offsets.model import DriveOffset, OffsetOrigin
from openaudiocopy.ui.workflows.layout_discovery import LayoutDiscoveryDialog


@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("fill", [False, True])
@pytest.mark.parametrize("offset", [-47, 47])
@pytest.mark.parametrize("outcome", ["resolved", "unresolved", "unavailable"])
def test_catalog_discovers_offset_context_before_reading(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    compressed: bool,
    fill: bool,
    offset: int,
    outcome: str,
) -> None:
    backend = ScriptedBackend()
    backend.identity = HardwareIdentity("Offset fixture", "1", "fake", "test")
    start = 2 if offset < 0 else 0
    backend.snapshot = replace(
        backend.snapshot,
        toc=full_toc(((1, start, False), (2, 3 + start, False), (3, 6, True))),
    )
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    boundary = 1 if offset < 0 else 3
    layout = replace(
        drive.layout,
        tracks=tuple(
            replace(track, pregap_known=track.number != boundary)
            for track in drive.layout.tracks
        ),
    )
    drive = drive.with_layout(layout)

    window = library_window(qtbot, tmp_path)
    controller = window.controller
    controller.settings.update(
        {
            "drive/extraction/mode": "burst",
            "drive/offset/accuraterip": False,
            "verification/ctdb": False,
            "verification/online": False,
            "general/show_status": False,
            "extraction/fill_missing_samples": fill,
            "catalog/fade_in": 0,
            "catalog/fade_out": 0,
        },
    )
    controller.drive_offsets.save(
        DriveOffset(backend.identity, frames=offset, origin=OffsetOrigin.MANUAL)
    )
    use_backend(controller, backend)
    controller.load_drive(drive)
    for track in controller.disc.tracks:
        track.checked = track.number == 1
    window.show()
    stages: list[str] = []

    def discover(
        session: HardwareSession, cancel: CancellationToken, **_kwargs: object
    ) -> LayoutDiscoveryResult:
        session.check_media(cancel)
        stages.append("discover")
        assert backend.reads == 0
        if outcome == "unresolved":
            return LayoutDiscoveryResult(
                layout, (LayoutIssue(boundary, "Boundary remains unknown"),)
            )

        # Both a measured audio extension and a measured lack of audio are valid
        # discovery results. Only the latter may justify the padding policy.
        at = 0 if offset < 0 else 5
        if outcome == "unavailable":
            at = start if offset < 0 else 3
        resolved = replace(
            layout,
            tracks=tuple(
                replace(
                    track,
                    pregap_known=True,
                    indices=(TrackIndex(0, SectorAddress(at)),),
                )
                if track.number == boundary
                else track
                for track in layout.tracks
            ),
        )
        return LayoutDiscoveryResult(resolved, ())

    def choose(*_args: object) -> str:
        stages.append("choose")
        return str(tmp_path)

    monkeypatch.setattr("openaudiocopy.application.layout.detect_layout", discover)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", choose)
    # The progress window closes when the run ends; the engine reports it.
    finished: list[JobResult] = []
    controller.engine.completed.connect(finished.append)
    try:
        controller.execute("catalog_compressed" if compressed else "catalog_wav")
        discovery = window.active_dialog
        assert isinstance(discovery, LayoutDiscoveryDialog)
        qtbot.waitUntil(lambda: window.active_dialog is not discovery)
        qtbot.wait(20)

        # An open pregap does not stop the extraction. The first track's open
        # pregap is every sector before it, as the TOC establishes, so the
        # audio before the track is read. An open data pregap ends the audio
        # before it at the assumed data boundary. The second track is shorter
        # than the two seconds assumed to be recorded as data, so nothing of it
        # is read and the audio after the first track counts as unavailable.
        unavailable = outcome == "unavailable" or (
            outcome == "unresolved" and offset > 0
        )
        if outcome == "unresolved" and offset > 0:
            assert "data track 03" in window.profiles.notice.text()
            updated = controller.audio_drive
            assert updated is not None
            data = updated.layout.tracks[2]
            assert data.data_boundary_assumed and not data.pregap_known
            assert updated.layout.audio_regions() == ((0, 3),)
        elif outcome == "unresolved":
            assert "no gap" not in window.profiles.notice.text()
            updated = controller.audio_drive
            assert updated is not None
            first = updated.layout.tracks[0]
            assert first.pregap_start == 0

        assert stages == ["discover", "choose"]
        wait_for_completion(qtbot, finished)
        result = finished[0]
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert len(result.outputs) == 1
        first, end = start * 588 + offset, (start + 3) * 588 + offset
        expected = backend.raw[first * 4 : end * 4]
        # Unavailable samples become silence, or, without filling, are left
        # out so that the file is shorter, as in EAC.
        if unavailable:
            silence = bytes(47 * 4) if fill else b""
            if offset < 0:
                expected = silence + expected[47 * 4 :]
            else:
                expected = expected[: -47 * 4] + silence
        path = result.outputs[0].path
        assert (decode(path) if compressed else read_wave(path)) == expected
        copy = result.tracks[0].passes[-1]
        missing = sum(span.frames for span in copy.missing_ranges)
        omitted = sum(span.frames for span in copy.omitted_ranges)
        assert missing == (47 if unavailable and fill else 0)
        assert omitted == (47 if unavailable and not fill else 0)
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())
