import json
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.detection import record_for
from support.scripted_drive import CachedBackend, DetectionBackend
from support.windows import use_backend

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.model import (
    DriveOptions,
    DriveRecord,
    Finding,
    Outcome,
)
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.detection.store import CapabilityStore
from openaudiocopy.devices.hardware.detection.strategy import configure
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow


@pytest.mark.parametrize("use_c2", [False, True])
def test_detect_save_reload_and_extract_matches_original_accuraterip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_c2: bool
) -> None:
    # The 72-sector fixture album cannot hold the 512-sector window that the
    # eviction floor requires, so the measured bound is used as it is here.
    monkeypatch.setattr(
        "openaudiocopy.devices.hardware.detection.strategy.MIN_EVICTION_SECTORS",
        SectorCount(1),
    )
    probe = DetectionBackend()
    token = CancellationToken()
    source = HardwareService(probe).load(probe.info.identifier, token)
    result = detect(source, token, clock=probe.clock)
    store = CapabilityStore(tmp_path / "drives")
    store.save(DriveRecord(result, DriveOptions(use_c2=use_c2)))

    # Another disc on the same modeled drive uses the saved capability result.
    backend = DetectionBackend()
    album = CachedBackend()
    backend.raw = album.raw
    backend.snapshot = album.snapshot
    backend.corrupt_first.add(0)
    backend.sector(0)  # Seed stale cached corruption before fresh extraction.
    drive = HardwareService(backend).load(backend.info.identifier, token)
    restored = CapabilityStore(store.directory).load(drive.identity)
    assert restored is not None
    drive = configure(drive, restored)
    reference = json.loads(
        (Path(__file__).parents[2] / "fixtures/accuraterip/extraction.json").read_text()
    )["discs"][0]
    response = tmp_path / "accuraterip.bin"
    response.write_bytes(bytes.fromhex(reference["response_hex"]))
    assert drive.secure_settings is not None
    # The saved choice decides whether one unflagged read delivers a block.
    assert drive.secure_settings.use_c2 == use_c2
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2, 3],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=drive.secure_settings),
        accuraterip_file=response,
    )
    job = ExtractionJob(plan, drive, token).run()
    assert job.phase == JobPhase.COMPLETED
    assert all(
        track.accuraterip.status == VerificationStatus.VERIFIED for track in job.tracks
    )
    chunks = []
    for path in sorted(tmp_path.rglob("*.wav")):
        with wave.open(str(path)) as audio:
            chunks.append(audio.readframes(audio.getnframes()))
    assert b"".join(chunks) == backend.raw


def test_hardware_strategy_takes_precedence_over_global_profile_flags(
    qtbot: QtBot, tmp_path: Path
) -> None:
    backend = CachedBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    record = record_for(backend)
    record = replace(record, options=DriveOptions(use_c2=True))
    drive = configure(drive, record)
    settings = Preferences(tmp_path / "current.cfg")
    settings.update(
        {
            "drive/extraction/mode": "secure",
            "drive/extraction/audio_cache": False,
            "drive/extraction/accurate_stream": False,
            "drive/extraction/c2_errors": False,
        }
    )
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite")
    qtbot.addWidget(window)
    use_backend(window.controller, backend)
    window.controller.load_drive(drive)
    dialog = window.controller.start_extraction(tmp_path)
    assert dialog.plan.settings.secure.bypass_cache
    assert not dialog.plan.settings.secure.align_reads
    assert dialog.plan.settings.secure.use_c2
    dialog.reject()


def test_secure_command_offers_detection_then_resumes_with_configured_drive(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openaudiocopy.ui.workflows.drive_features import DriveFeaturesDialog

    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    drive = drive.with_layout(
        replace(
            drive.layout,
            tracks=tuple(replace(t, pregap_known=True) for t in drive.layout.tracks),
        )
    )
    settings = Preferences(tmp_path / "current.cfg")
    settings.update({"drive/extraction/mode": "secure", "tools/create_cue": False})
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite")
    qtbot.addWidget(window)
    controller = window.controller
    use_backend(controller, backend)
    controller.load_drive(drive)
    controller.disc.title = "Unsaved album edit"
    starts = []
    monkeypatch.setattr(
        controller,
        "start_extraction",
        lambda *a, **kw: starts.append(controller.audio_drive),
    )
    measured = record_for(backend)
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.drive_features.detect",
        lambda *_args, **_kwargs: measured.detection,
    )

    controller.execute("test_tracks")
    dialog = window.active_dialog
    assert isinstance(dialog, DriveFeaturesDialog)
    assert not starts
    dialog.start_detection()
    qtbot.waitUntil(lambda: dialog.record is not None and not dialog.busy)
    assert not starts
    dialog.save()
    qtbot.waitUntil(lambda: bool(starts))

    assert len(starts) == 1
    configured = starts[0]
    assert configured is not None
    assert configured.info.supports_fresh_reads
    assert configured.info.requires_cache_bypass
    assert configured.layout is drive.layout
    assert controller.disc.title == "Unsaved album edit"
    assert controller.drive_capabilities.load(drive.identity) == measured


def test_uncleared_cache_or_cancelled_setup_never_starts_secure_read(
    qtbot: QtBot, tmp_path: Path
) -> None:
    from openaudiocopy.devices.hardware.detection.model import CacheDetection
    from openaudiocopy.ui.workflows.drive_features import DriveFeaturesDialog

    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    settings = Preferences(tmp_path / "current.cfg")
    settings.update({"drive/extraction/mode": "secure"})
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite")
    qtbot.addWidget(window)
    controller = window.controller
    use_backend(controller, backend)
    controller.load_drive(drive)
    resumed = []
    assert not controller.prepare_secure_read(lambda: resumed.append(True))
    dialog = window.active_dialog
    assert isinstance(dialog, DriveFeaturesDialog)
    measured = record_for(backend)
    uncleared = CacheDetection(
        Finding(Outcome.YES, "Caching detected, but no tested method worked", 18)
    )
    dialog.record = replace(
        measured,
        detection=replace(measured.detection, cache=uncleared),
    )
    dialog.save()
    qtbot.wait(10)
    assert not resumed
    assert controller.audio_drive is not None
    assert not controller.audio_drive.info.supports_fresh_reads

    assert not controller.prepare_secure_read(lambda: resumed.append(True))
    dialog = window.active_dialog
    assert isinstance(dialog, DriveFeaturesDialog)
    dialog.reject()
    qtbot.wait(10)
    assert not resumed


def test_inconclusive_cache_setup_resumes_secure_read_with_the_assumed_rule(
    qtbot: QtBot, tmp_path: Path
) -> None:
    from openaudiocopy.devices.hardware.detection.model import CacheDetection, unknown
    from openaudiocopy.ui.workflows.drive_features import DriveFeaturesDialog

    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    settings = Preferences(tmp_path / "current.cfg")
    settings.update({"drive/extraction/mode": "secure"})
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite")
    qtbot.addWidget(window)
    controller = window.controller
    use_backend(controller, backend)
    controller.load_drive(drive)
    resumed = []
    assert not controller.prepare_secure_read(lambda: resumed.append(True))
    dialog = window.active_dialog
    assert isinstance(dialog, DriveFeaturesDialog)
    measured = record_for(backend)
    inconclusive = replace(
        measured,
        detection=replace(
            measured.detection,
            cache=CacheDetection(unknown()),
        ),
    )
    dialog.record = inconclusive

    details = dialog.show_details()
    assert details is not None
    assert "Cache behavior could not be measured" in details.assumptions.text()
    details.reject()
    dialog.save()
    qtbot.waitUntil(lambda: bool(resumed))

    assert controller.audio_drive is not None
    assert controller.audio_drive.info.supports_fresh_reads
    assert controller.audio_drive.info.requires_cache_bypass
    # The saved detection still records that nothing was measured.
    assert controller.drive_capabilities.load(drive.identity) == inconclusive
