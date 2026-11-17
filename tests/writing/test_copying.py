import wave
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.application.writing.copy_storage import discard_copy, load_copy
from openaudiocopy.application.writing.copying import DiscCopyService
from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.planning.plan import ExtractionSettings
from openaudiocopy.core.writing.devices import WriteOptions
from openaudiocopy.core.writing.model import plan_disc
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.demo.writing import CONDITIONS, VirtualWriter

from .test_preparation import wave_file


def test_copy_discovers_and_retains_extended_hidden_audio(tmp_path: Path) -> None:
    token = CancellationToken()
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.HTOA_NEGATIVE
    )
    backend = workspace.writer
    writer = WritingService(backend, tmp_path / "writes", backend.load, backend.reserve)
    service = DiscCopyService(writer, tmp_path / "copies")
    image = service.prepare(
        workspace.drive,
        ExtractionSettings(use_accuraterip=False),
        token,
        lambda _: None,
        lambda _: None,
    )
    assert sum(part.frames for part in image.opened.project.prefix) == 150 * 588
    with wave.open(str(image.image), "rb") as audio:
        assert audio.getnframes() == (workspace.drive.layout.lead_out + 150) * 588
        assert any(audio.readframes(150 * 588))
    assert any("before sector zero" in notice for notice in image.warnings)
    # An unsupported recorder refuses before writing, rather than dropping it.
    result = service.write(image, backend.media, WriteOptions(), token, lambda _: None)
    assert not result.written and "before sector zero" in result.error
    assert backend.media.blank and image.image.exists()


def source_disc(root: Path) -> VirtualWriter:
    token = CancellationToken()
    root.mkdir()
    first, second = root / "first.wav", root / "second.wav"
    wave_file(first, 375 * 588, value=1234)
    wave_file(second, 325 * 588, value=4321)
    opened = open_files((first, second), token)
    tracks = (
        replace(
            opened.project.tracks[0],
            index_one=75 * 588,
            indices=(200 * 588,),
            pre_emphasis=True,
        ),
        replace(opened.project.tracks[1], index_one=25 * 588, copy_permitted=True),
    )
    opened = replace(opened, project=replace(opened.project, tracks=tracks))
    writer = VirtualWriter(root / "recorder", identifier="virtual:source")
    service = WritingService(writer, root / "writes", writer.load, writer.reserve)
    result = service.write(opened, writer.media, WriteOptions(), token, lambda _: None)
    assert result.written and result.verification_status == "Matched"
    return writer


@pytest.mark.parametrize("same_drive", [False, True])
def test_complete_copy_preserves_pcm_gaps_indices_and_flags(
    tmp_path: Path, same_drive: bool
) -> None:
    token = CancellationToken()
    source = source_disc(tmp_path / "source")
    expected = source.path.read_bytes()
    expected_layout = source.load(source.recorder.identifier, token).layout
    destination = source if same_drive else VirtualWriter(tmp_path / "destination")
    writer = WritingService(
        destination, tmp_path / "writes", destination.load, destination.reserve
    )
    service = DiscCopyService(writer, tmp_path / "copies")
    copied = service.prepare(
        source.load(source.recorder.identifier, token),
        ExtractionSettings(),
        token,
        lambda _: None,
        lambda _: None,
    )
    assert load_copy(copied.receipt, token) == copied
    planned = plan_disc(copied.opened.project)
    assert planned.lead_out == expected_layout.lead_out
    assert tuple(t.index_one for t in planned.tracks) == (75, 400)
    assert planned.tracks[0].indices == (200,)
    assert planned.tracks[0].metadata.pre_emphasis
    assert planned.tracks[1].metadata.copy_permitted

    if same_drive:
        source.insert(CONDITIONS[0], token)
    result = service.write(
        copied, destination.media, WriteOptions(), token, lambda _: None
    )
    assert result.written and result.verification_status == "Matched", result.error
    assert destination.path.read_bytes() == expected
    assert copied.image.exists()
    discard_copy(copied, token)
    assert not copied.image.exists() and not copied.receipt.exists()


def test_failed_burn_can_retry_retained_copy_after_restart(tmp_path: Path) -> None:
    token = CancellationToken()
    source = source_disc(tmp_path / "source")
    destination = VirtualWriter(tmp_path / "destination")
    writer = WritingService(
        destination, tmp_path / "writes", destination.load, destination.reserve
    )
    service = DiscCopyService(writer, tmp_path / "copies")
    copied = service.prepare(
        source.load(source.recorder.identifier, token),
        ExtractionSettings(),
        token,
        lambda _: None,
        lambda _: None,
    )
    destination.insert(CONDITIONS[2], token)
    result = service.write(
        copied, destination.media, WriteOptions(), token, lambda _: None
    )
    assert not result.written
    assert copied.image.exists()
    source.insert(CONDITIONS[0], token)
    restored = load_copy(copied.receipt, token)
    destination.insert(CONDITIONS[0], token)
    result = service.write(
        restored, destination.media, WriteOptions(), token, lambda _: None
    )
    assert result.written and result.verification_status == "Matched"


def test_changed_copy_is_neither_burned_nor_discarded(tmp_path: Path) -> None:
    token = CancellationToken()
    source = source_disc(tmp_path / "source")
    writer = WritingService(source, tmp_path / "writes", source.load, source.reserve)
    service = DiscCopyService(writer, tmp_path / "copies")
    copied = service.prepare(
        source.load(source.recorder.identifier, token),
        ExtractionSettings(),
        token,
        lambda _: None,
        lambda _: None,
    )
    with copied.image.open("r+b") as stream:
        stream.seek(-4, 2)
        stream.write(bytes(4))
    source.insert(CONDITIONS[0], token)
    with pytest.raises(ValueError, match="changed"):
        service.write(copied, source.media, WriteOptions(), token, lambda _: None)
    with pytest.raises(ValueError, match="changed"):
        discard_copy(copied, token)
    assert copied.image.exists() and copied.receipt.exists()
    assert source.media.blank


def test_cancelled_source_does_not_create_a_writable_copy(tmp_path: Path) -> None:
    token = CancellationToken()
    source = source_disc(tmp_path / "source")
    writer = WritingService(source, tmp_path / "writes", source.load, source.reserve)
    service = DiscCopyService(writer, tmp_path / "copies")

    def progress(event: JobProgress) -> None:
        if event.phase == JobPhase.READING:
            token.cancel()

    with pytest.raises(JobCancelled):
        service.prepare(
            source.load(source.recorder.identifier, token),
            ExtractionSettings(),
            token,
            progress,
            lambda _: None,
        )
    assert not tuple(service.root.rglob("copy.json"))
