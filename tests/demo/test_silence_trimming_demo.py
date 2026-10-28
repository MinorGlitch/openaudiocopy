"""Trimming uses ordinary virtual hardware and offline verification services."""

from pathlib import Path

import pytest
from core.test_selected_extraction import read_wave
from core.test_silence_trimming import reference_trim

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode


@pytest.mark.parametrize(
    ("key", "mode"),
    [
        ("quick", OutputMode.TRACKS),
        ("quick", OutputMode.INDICES),
        ("quick", OutputMode.IMAGE),
        ("extra", OutputMode.TRACKS),
        ("horizons", OutputMode.CATALOG),
    ],
)
def test_virtual_trimming_keeps_frozen_source_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, mode: OutputMode
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    album = album_by_key(key)
    workspace = open_workspace(tmp_path / "workspace", album, Scenario.CLEAN)
    token = CancellationToken()
    discovered = discover_drive_layout(workspace.drive, token)
    drive = workspace.drive.with_layout(discovered.layout)
    full = mode != OutputMode.CATALOG
    selected = (
        [t.number for t in drive.layout.tracks if t.kind == TrackKind.AUDIO]
        if full
        else [1]
    )
    (tmp_path / "output").mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        selected,
        {},
        tmp_path / "output",
        ExtractionSettings(use_accuraterip=True, use_ctdb=True),
        trim_silence=True,
        output_mode=mode,
        catalog=None if full else CatalogSettings(60, 1, 0, 0),
    )
    result = extract(
        plan,
        drive,
        token,
        lambda _: None,
        AccurateRipProvider(workspace.resources),
        FetchMode.OFFLINE,
        ctdb_provider=CTDBProvider(workspace.resources),
    )
    assert result.phase == JobPhase.COMPLETED, result.failure
    removed = 0
    for file, output in zip(plan.output.files, result.outputs, strict=True):
        raw = b"".join(
            AlbumPcm(album.layout).read(span.source.start, span.source.frames)
            for span in file.spans
        )
        expected = reference_trim(raw)[0] if plan.effective_trim else raw
        assert read_wave(output.path) == expected
        assert output.processing
        assert output.processing.trim.frames == len(expected) // 4
        removed += file.frames - output.digest.frames

    if full:
        assert all(
            t.accuraterip.status == VerificationStatus.VERIFIED for t in result.tracks
        )
        assert result.ctdb[0].status == VerificationStatus.VERIFIED
        assert bool(removed) == plan.effective_trim
    else:
        assert result.tracks[0].accuraterip.status == VerificationStatus.INCOMPLETE
    if mode == OutputMode.INDICES:
        assert any(output.digest.frames == 0 for output in result.outputs)
    if mode == OutputMode.IMAGE:
        assert result.cue_sheets and plan.processing_warnings
