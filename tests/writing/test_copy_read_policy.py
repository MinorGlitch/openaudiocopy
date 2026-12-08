"""The source-read button uses the same limits as ordinary extraction."""

import wave
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.playback_ui import close, window_for
from support.read_policy import RecordedWaitsControl

from openaudiocopy.application.writing.copy_storage import CopyImage
from openaudiocopy.application.writing.copying import DiscCopyService
from openaudiocopy.core.control import CancellationToken, ReadClock
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.jobs.model import JobProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.layout.edges import MIN_CD_LBA
from openaudiocopy.core.models.read_policy import ReadPolicy
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.core.planning.plan import ExtractionSettings
from openaudiocopy.demo.timing import ReadTiming
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.ui.writing.copy import CopyDiscWindow


@pytest.mark.parametrize("policy", ["cooling", "limit", "disabled"])
def test_source_button_applies_current_read_policy(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    policy: str,
) -> None:
    main, _ = window_for(qtbot, tmp_path)
    clock = RecordedWaitsControl()
    requests: list[ReadPolicy] = []
    original_prepare = DiscCopyService.prepare

    def timed_read(
        self: ReadTiming,
        start: int,
        count: int,
        speed_kbps: int,
        cancel: CancellationToken,
        *,
        cached: bool,
        fast: bool,
    ) -> None:
        cancel.wait(3)

    def prepare(
        service: DiscCopyService,
        drive: AudioDrive,
        settings: ExtractionSettings,
        cancel: CancellationToken,
        progress: Callable[[JobProgress], None],
        status: Callable[[str], None],
        *,
        mode: FetchMode = FetchMode.OFFLINE,
    ) -> CopyImage:
        requests.append(settings.policy)
        # Replace only the clock and waiting, retaining the production copy,
        # hardware-session, extraction and output-validation paths.
        return original_prepare(
            service, drive, settings, clock, progress, status, mode=mode
        )

    monkeypatch.setattr(ReadTiming, "wait", timed_read)
    monkeypatch.setattr(DiscCopyService, "prepare", prepare)
    monkeypatch.setattr(
        "openaudiocopy.application.extraction_tasks.service.ExtractionJob",
        partial(ExtractionJob, read_clock=ReadClock(lambda: clock.now)),
    )

    try:
        main.controller.execute("copy_disc")
        copier = main.document_windows[-1]
        assert isinstance(copier, CopyDiscWindow)
        qtbot.waitUntil(lambda: not copier.busy and copier.media is not None)

        # Changes made after opening the window must apply to its next read.
        main.controller.settings.update(
            {
                "drive/extraction/mode": "burst",
                "extraction/skip_errors": True,
                "extraction/limit_duration": policy == "limit",
                "extraction/duration_multiplier": 1,
                "extraction/cool_drive": policy == "cooling",
                "extraction/cool_interval": 1,
                "extraction/cool_duration": 1,
            }
        )
        copier.read.click()
        # The read starts once the drive is handed over, which can wait for a
        # drive check in progress. Until then the window is not yet busy.
        qtbot.waitUntil(lambda: bool(requests) and not copier.busy, timeout=30000)

        assert requests == [
            ReadPolicy(
                skip_errors=True,
                duration_multiplier=1 if policy == "limit" else None,
                cooling_interval_seconds=60 if policy == "cooling" else 0,
                cooling_duration_seconds=60 if policy == "cooling" else 0,
            )
        ]
        if policy == "limit":
            assert copier.image is None
            assert not copier.write.isEnabled()
            assert "Incomplete source extraction" in copier.status.text()
            assert not list(copier.copy_service.root.rglob("*.wav"))
            return

        image = copier.image
        assert image is not None, copier.status.text()
        assert copier.write.isEnabled()
        assert clock.now >= 60
        assert (60 in clock.waits) == (policy == "cooling")
        workspace = main.controller.virtual_workspace
        assert workspace is not None
        # The drive reads the first pregap, so the copy begins at sector -150.
        frames = int(workspace.backend.layout.lead_out - MIN_CD_LBA) * 588
        expected = workspace.backend.source.read(
            SampleFramePosition(MIN_CD_LBA * 588), SampleFrameCount(frames)
        )
        with wave.open(str(image.image), "rb") as audio:
            assert audio.getnframes() == frames
            assert audio.readframes(frames) == expected
    finally:
        close(qtbot, main)
