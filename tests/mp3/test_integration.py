"""Lossy encoding shares normal plans, publication, restart and offline services."""

from pathlib import Path

import pytest
from conversion.test_conversion import tagged_flac
from conversion.test_recovery import interrupt
from outputs.helpers import image_drive
from pytestqt.qtbot import QtBot

from openaudiocopy.application.conversion.job import run_conversion
from openaudiocopy.application.conversion.model import WAVE_OUTPUT, ConversionOptions
from openaudiocopy.application.conversion.prepare import prepare_conversion
from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.model import SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.codec import ValidationKind
from openaudiocopy.core.models.encoding import BitrateMode, Mp3Settings, OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.encoding.id3 import grouped_tags, read_metadata
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.cfg import load_profile
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.settings.outputs import OutputPresetsPage

from .test_codec import decode

MP3 = OutputPreset(identifier="mp3", name="Portable MP3", settings=Mp3Settings())


def test_conversion_and_decompression_preserve_source_and_report_loss(
    tmp_path: Path,
) -> None:
    path = tmp_path / "original.flac"
    tags = tagged_flac(path)
    original = path.read_bytes()
    token = CancellationToken()
    queue = EncodingQueue(database=tmp_path / "queue.sqlite3", workers=2)
    try:
        plan = prepare_conversion(
            (path,), tmp_path, ConversionOptions((OutputPreset(), MP3)), token
        )
        result = run_conversion(plan, queue, token)
        assert result.status == "Completed", result.error
        lossless, lossy = result.tasks
        assert (
            lossless.validation is not None
            and lossless.validation.kind == ValidationKind.IDENTICAL_PCM
        )
        assert (
            lossy.validation is not None
            and lossy.validation.kind == ValidationKind.LOSSY_AUDIO
        )
        actual, warnings = read_metadata(lossy.request.destination)
        assert not warnings
        assert grouped_tags(actual.values) == grouped_tags(tags.values)
        assert set(actual.pictures) == set(tags.pictures)
        receipt = (plan.directory / "conversion.log").read_text()
        assert receipt.count("decoded PCM matches") == 1
        assert "Lossy output validated" in receipt
        decoded = run_conversion(
            prepare_conversion(
                (lossy.request.destination,),
                tmp_path,
                ConversionOptions((WAVE_OUTPUT,)),
                token,
            ),
            queue,
            token,
        )
        assert decoded.status == "Completed", decoded.error
        assert decode(decoded.tasks[0].request.destination) == decode(
            lossy.request.destination
        )
        assert path.read_bytes() == original
        assert not list(plan.directory.rglob("*.pcm"))
    finally:
        queue.close()
    reopened = EncodingQueue(database=tmp_path / "queue.sqlite3")
    try:
        assert reopened.snapshots()[1].validation == lossy.validation
    finally:
        reopened.close()


@pytest.mark.parametrize(
    "stage", ["decoding", "prepared", "linked", "completed", "state"]
)
def test_mp3_restart_retains_validation_and_original(
    tmp_path: Path, stage: str
) -> None:
    original = tmp_path / "original.flac"
    tagged_flac(original)
    before = original.read_bytes()
    directory = interrupt(tmp_path, stage, "mp3")
    queue = EncodingQueue(database=tmp_path / "queue.sqlite3")
    try:
        (task,) = queue.snapshots()
        queue.retry(task.identifier)
        (completed,) = queue.wait((task.identifier,), CancellationToken())
        assert completed.status == EncodingStatus.COMPLETE, completed.error
        assert completed.validation is not None
        assert completed.validation.kind == ValidationKind.LOSSY_AUDIO
        assert (
            len(decode(completed.request.destination))
            == completed.request.source.digest.frames * 4
        )
        assert "decoded PCM matches" not in (directory / "conversion.log").read_text()
        assert not list(directory.rglob(".encode-*"))
        assert original.read_bytes() == before
    finally:
        queue.close()


@pytest.mark.parametrize(
    "mode", [OutputMode.TRACKS, OutputMode.IMAGE, OutputMode.INDICES]
)
def test_extraction_mixed_codecs_cue_reimport(tmp_path: Path, mode: OutputMode) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        output_mode=mode,
        create_cue=mode != OutputMode.INDICES,
        encodings=(OutputPreset(), MP3),
        encoding_workers=2,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    mp3 = [o for o in result.outputs if o.path.suffix == ".mp3"]
    assert mp3 and all(
        o.validation and o.validation.kind == ValidationKind.LOSSY_AUDIO for o in mp3
    )
    assert all(len(decode(o.path)) == o.digest.frames * 4 for o in mp3)
    assert not result.retained_audio
    if mode == OutputMode.INDICES:
        return
    cue = next(c for c in result.cue_sheets if '.mp3" MP3' in c.read_text())
    split = prepare_split(
        cue, tmp_path, SplitOptions(SplitMode.WITH_GAPS), CancellationToken()
    )
    split_result = run_split(split, CancellationToken())
    assert split_result.status == "Completed", split_result.error


def test_mp3_settings_roundtrip(qtbot: QtBot, tmp_path: Path) -> None:
    preferences = Preferences(tmp_path / "current.cfg")
    dialog = SettingsDialog("compression", settings=preferences)
    qtbot.addWidget(dialog)
    page = dialog.pages["Output Presets"]
    assert isinstance(page, OutputPresetsPage)
    page._add(codec="mp3")
    assert (
        page.codec_options.quality.isEnabled()
        and not page.codec_options.bitrate.isEnabled()
    )
    page.codec_options.mode.setCurrentIndex(
        page.codec_options.mode.findData(BitrateMode.ABR)
    )
    assert (
        not page.codec_options.quality.isEnabled()
        and page.codec_options.bitrate.isEnabled()
    )
    page.codec_options.bitrate.setCurrentIndex(page.codec_options.bitrate.findData(256))
    page.program.setText("/my selected LAME")
    dialog.accept()
    saved = load_profile(tmp_path / "current.cfg").outputs[-1]
    assert saved.settings == Mp3Settings(mode=BitrateMode.ABR, bitrate_kbps=256)
    assert saved.executable == "/my selected LAME"
