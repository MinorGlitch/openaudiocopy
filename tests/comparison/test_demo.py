"""Offline examples use generated album PCM through the real file workflow."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.application.comparison import FileComparison, compare_files
from openaudiocopy.core.comparison.model import CompareOptions, OffsetStatus, region
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.demo.catalog import ALBUMS
from openaudiocopy.demo.comparison import create_examples
from openaudiocopy.ui.workflows.virtual_disc import VirtualDiscDialog


def test_authored_examples_through_production_comparison(tmp_path: Path) -> None:
    directory = create_examples(tmp_path, ALBUMS[1], CancellationToken())
    original = directory / "original.wav"
    options = CompareOptions()

    def compare(second: str) -> FileComparison:
        return compare_files(original, directory / second, options, CancellationToken())

    assert compare("identical.flac").exact.identical
    shifted = compare("shifted-plus-47.wav")
    assert shifted.offset.frames == 47
    assert shifted.aligned is not None
    assert shifted.aligned.mismatched_frames == 0
    assert shifted.aligned.first_unmatched == 0
    assert shifted.aligned.second_unmatched == 47
    damaged = compare("damaged.wav")
    assert damaged.offset.frames == 0
    assert damaged.exact.mismatched_frames == 10
    assert damaged.exact.regions[0].first == region(40000, 40010)
    shortened = compare("shortened.wav")
    assert shortened.exact.mismatched_frames == 0
    assert shortened.exact.first_unmatched == 1176
    silence = compare_files(
        directory / "silence.wav",
        directory / "silence.flac",
        options,
        CancellationToken(),
    )
    assert silence.exact.identical
    assert silence.offset.status == OffsetStatus.INCONCLUSIVE
    assert not tuple(directory.glob(".encoding-*"))
    assert len(tuple(directory.iterdir())) == 8


def test_real_virtual_range_output_compares_with_the_authored_examples(
    tmp_path: Path,
) -> None:
    from openaudiocopy.application.layout import discover_drive_layout
    from openaudiocopy.core.jobs.model import JobPhase
    from openaudiocopy.core.jobs.runner import ExtractionJob
    from openaudiocopy.core.models.output import OutputMode
    from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
    from openaudiocopy.demo.catalog import Scenario
    from openaudiocopy.demo.workspace import open_workspace

    token = CancellationToken()
    album = ALBUMS[1]
    workspace = open_workspace(tmp_path / "workspace", album, Scenario.CLEAN)
    discovered = discover_drive_layout(workspace.drive, token)
    drive = workspace.drive.with_layout(discovered.layout)
    start = album.layout.tracks[0].start * 588
    plan = make_plan(
        drive.info,
        drive.layout,
        [],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, use_ctdb=False),
        output_mode=OutputMode.RANGE,
        selection=region(start, start + 8 * 44100),
    )
    extracted = ExtractionJob(plan, drive, token).run()
    assert extracted.phase == JobPhase.COMPLETED, extracted.failure
    examples = create_examples(tmp_path, album, token)
    compared = compare_files(
        extracted.outputs[0].path,
        examples / "identical.flac",
        CompareOptions(),
        token,
    )
    assert compared.exact.identical
    assert compared.exact.compared_frames == 8 * 44100


def test_example_cancellation_removes_only_its_new_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openaudiocopy.demo.audio import AlbumPcm

    existing = tmp_path / "original.wav"
    existing.write_bytes(b"do not touch")
    cancel = CancellationToken()
    read = AlbumPcm.read

    def interrupt(
        self: AlbumPcm, start: SampleFramePosition, count: SampleFrameCount
    ) -> bytes:
        cancel.cancel()
        return read(self, start, count)

    monkeypatch.setattr(AlbumPcm, "read", interrupt)
    with pytest.raises(JobCancelled):
        create_examples(tmp_path, ALBUMS[1], cancel)
    assert tuple(tmp_path.iterdir()) == (existing,)
    assert existing.read_bytes() == b"do not touch"


def test_virtual_chooser_exports_files_offline(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openaudiocopy.ui.workflows.virtual_disc import QFileDialog

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    dialog = VirtualDiscDialog()
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.examples.click()
    assert dialog.busy and not dialog.examples.isEnabled()
    qtbot.waitUntil(lambda: not dialog.busy, timeout=10000)
    assert "Examples saved" in dialog.description.text()
    assert len(tuple(tmp_path.glob("*/README.txt"))) == 1
    assert dialog.examples.isEnabled()
    dialog.close()
