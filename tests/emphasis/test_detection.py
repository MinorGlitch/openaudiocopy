from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.application.emphasis import detect_drive_emphasis
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.emphasis import DiscEmphasis, Emphasis, EmphasisOverride
from openaudiocopy.demo.catalog import ALBUMS, Scenario
from openaudiocopy.demo.workspace import open_workspace


def test_flagged_virtual_album_keeps_offline_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openaudiocopy.application.extraction import extract
    from openaudiocopy.application.layout import discover_drive_layout
    from openaudiocopy.core.jobs.model import JobPhase
    from openaudiocopy.core.models.encoding import OutputPreset
    from openaudiocopy.core.models.verification import VerificationStatus
    from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
    from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
    from openaudiocopy.external.ctdb.provider import CTDBProvider
    from openaudiocopy.external.resources import FetchMode

    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    workspace = open_workspace(tmp_path / "workspace", ALBUMS[1], Scenario.PRE_EMPHASIS)
    cancel = CancellationToken()
    layout = discover_drive_layout(workspace.drive, cancel).layout
    drive = workspace.drive.with_layout(layout)
    drive = drive.with_layout(detect_drive_emphasis(drive, cancel).layout)
    output = tmp_path / "output"
    output.mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        list(range(1, 7)),
        {},
        output,
        ExtractionSettings(use_accuraterip=True, use_ctdb=True),
        encodings=(OutputPreset(deemphasis=True),),
    )
    result = extract(
        plan,
        drive,
        cancel,
        lambda _: None,
        AccurateRipProvider(workspace.resources),
        FetchMode.OFFLINE,
        ctdb_provider=CTDBProvider(workspace.resources),
    )
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.ctdb[0].status == VerificationStatus.VERIFIED
    assert all(
        t.accuraterip.status == VerificationStatus.VERIFIED for t in result.tracks
    )
    # Track 4 also contains track 5's emphasized pregap (append-to-previous).
    assert [
        bool(o.validation and o.validation.deemphasis_applied) for o in result.outputs
    ] == [True, False, True, True, True, False]


@pytest.mark.parametrize(
    "scenario",
    [Scenario.PRE_EMPHASIS, Scenario.EMPHASIS_CONFLICT, Scenario.EMPHASIS_UNAVAILABLE],
)
def test_virtual_detection_uses_hardware_commands(
    tmp_path: Path, scenario: Scenario
) -> None:
    workspace = open_workspace(tmp_path, ALBUMS[1], scenario)
    result = detect_drive_emphasis(workspace.drive, CancellationToken())
    first = result.layout.tracks[0].emphasis
    if scenario == Scenario.PRE_EMPHASIS:
        assert first.toc is True and first.subchannel == Emphasis.PRESENT
        assert first.status == Emphasis.PRESENT
        assert result.layout.tracks[1].emphasis.status == Emphasis.ABSENT
    elif scenario == Scenario.EMPHASIS_CONFLICT:
        assert first.toc is False and first.subchannel == Emphasis.PRESENT
        assert first.status == Emphasis.CONFLICT
    else:
        assert first.toc is True and first.subchannel == Emphasis.UNKNOWN
        assert first.status == Emphasis.PRESENT and result.issues
    assert first.checked
    assert workspace.drive.with_layout(result.layout).layout == result.layout


def test_override_preserves_original_observations() -> None:
    observation = DiscEmphasis(toc=False, subchannel=Emphasis.PRESENT, checked=True)
    assert observation.status == Emphasis.CONFLICT
    selected = replace(observation, override=EmphasisOverride.PRESENT)
    assert selected.status == Emphasis.PRESENT
    assert selected.toc is False and selected.subchannel == Emphasis.PRESENT
    assert replace(selected, override=EmphasisOverride.AUTO) == observation
