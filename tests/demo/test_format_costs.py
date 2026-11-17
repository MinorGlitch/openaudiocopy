"""Virtual drive configuration measures format cost through ordinary services."""

from pathlib import Path

import pytest

from openaudiocopy.application.extraction import extract
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.devices.hardware.detection.model import DriveRecord, Outcome
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.external.resources import FetchMode


def test_virtual_slow_c2_selects_pcm_and_extracts_verified_audio_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_network(*args: object, **kwargs: object) -> None:
        pytest.fail("Virtual format-cost scenario attempted a network request")

    monkeypatch.setattr(HttpxTransport, "send", no_network)
    root = tmp_path / "virtual"
    workspace = open_workspace(root, album_by_key("quick"), Scenario.SLOW_C2)
    workspace.backend.fast = False
    token = CancellationToken()
    elapsed = 0.0

    def wait(seconds: float) -> None:
        nonlocal elapsed
        token.check()
        elapsed += seconds

    monkeypatch.setattr(token, "wait", wait)
    result = detect(workspace.drive, token, clock=lambda: elapsed)
    assert result.c2_support.outcome == Outcome.YES
    assert result.read_timings is not None
    assert result.read_timings.pcm_faster
    workspace.capabilities.save(DriveRecord(result))

    loaded = open_workspace(root, album_by_key("quick"), Scenario.SLOW_C2)
    loaded.backend.fast = True
    settings = loaded.drive.secure_settings
    assert settings is not None and not settings.use_c2
    destination = tmp_path / "output"
    destination.mkdir()
    plan = make_plan(
        loaded.drive.info,
        loaded.drive.layout,
        [1],
        {},
        destination,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=settings),
    )
    extracted = extract(
        plan,
        loaded.drive,
        token,
        lambda _: None,
        AccurateRipProvider(loaded.resources),
        FetchMode.OFFLINE,
    )
    assert extracted.phase == JobPhase.COMPLETED, extracted.failure
    assert extracted.tracks[0].accuraterip.status == VerificationStatus.VERIFIED
    assert extracted.tracks[0].output_checked
