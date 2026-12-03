"""Lossy encoding shares normal plans, publication, restart and offline services."""

import hashlib
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.audio import read_audio, write_audio
from support.conversion import interrupt, tagged_flac
from support.extraction_jobs import run_extraction
from support.mp3 import MP3, decode
from support.outputs import image_drive
from support.playback import player, region

from openaudiocopy.application.conversion.job import run_conversion
from openaudiocopy.application.conversion.model import WAVE_OUTPUT, ConversionOptions
from openaudiocopy.application.conversion.prepare import prepare_conversion
from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.model import SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.codec import ValidationKind
from openaudiocopy.core.models.encoding import BitrateMode, Mp3Settings, OutputPreset
from openaudiocopy.core.models.id3 import Id3Settings, Id3Text, Id3Version
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, ReadFault, demonstration_drive
from openaudiocopy.encoding.adapter import EncoderIdentity
from openaudiocopy.encoding.id3 import grouped_tags, read_metadata
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.mp3 import Mp3Adapter
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.playback.audition import saved_auditions
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.cfg import load_profile
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.settings.outputs import OutputPresetsPage
from openaudiocopy.ui.workflows.audition import AuditionDialog
from openaudiocopy.ui.workflows.compare_audio import CompareAudioDialog
from openaudiocopy.ui.workflows.convert_audio import ConvertAudioDialog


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
            (path,),
            tmp_path,
            # ID3v2.4 keeps repeated values apart; v2.3 joins them with /.
            ConversionOptions(
                (OutputPreset(), MP3),
                id3=Id3Settings(version=Id3Version.V2_4, text=Id3Text.UTF8),
            ),
            token,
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


@pytest.mark.process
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
        # The MP3 files have a sheet of their own only in a folder of their own.
        encodings=(OutputPreset(), replace(MP3, folder="MP3")),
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


def test_mixed_image_restart_keeps_lossless_output_and_retained_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        output_mode=OutputMode.IMAGE,
        encodings=(OutputPreset(), replace(MP3, folder="MP3")),
        encoding_workers=2,
    )
    database = tmp_path / "queue.sqlite3"
    queue = EncodingQueue(database=database, workers=2)

    def unavailable(
        _source: Path,
        _destination: Path,
        _expected: PcmDigest,
        _tags: EncoderMetadata,
        _preset: OutputPreset,
        _identity: EncoderIdentity,
        _cancel: CancellationToken,
        _progress: Callable[[str, int], None],
    ) -> None:
        raise OSError("Temporarily unavailable MP3 encoder")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(Mp3Adapter, "encode", staticmethod(unavailable))
            result = ExtractionJob(
                plan, drive, CancellationToken(), encoding_queue=queue
            ).run()
        assert result.phase == JobPhase.FAILED
        lossless, lossy = queue.snapshots()
        assert lossless.status == EncodingStatus.COMPLETE
        assert lossy.status == EncodingStatus.FAILED
        original_flac = lossless.request.destination.read_bytes()
        retained_pcm = lossy.request.source.path.read_bytes()
        assert lossless.request.source.path == lossy.request.source.path
        # A bare job publishes no log or manifest; the application lifecycle
        # owns those files and tests/encoding covers them across restarts.
        queue.discard(lossless.identifier)
        assert lossy.request.source.path.read_bytes() == retained_pcm
    finally:
        queue.close()

    queue = EncodingQueue(database=database)
    try:
        queue.retry(lossy.identifier)
        (resumed,) = queue.wait((lossy.identifier,), CancellationToken())
        assert resumed.status == EncodingStatus.COMPLETE, resumed.error
        assert not resumed.error
        checked = resumed.validation
        assert checked is not None and checked.kind == ValidationKind.LOSSY_AUDIO
        pcm = decode(resumed.request.destination)
        assert checked.decoded.sha256 == hashlib.sha256(pcm).hexdigest()
        assert checked.decoded.sha256 != resumed.request.source.digest.sha256
        assert len(pcm) == len(retained_pcm)
        assert lossless.request.destination.read_bytes() == original_flac
        assert not resumed.request.source.path.exists()
        assert not list(plan.output_directory.rglob(".encode-*"))
        mp3_cue = resumed.request.destination.with_suffix(".cue")
        assert '.mp3" MP3' in mp3_cue.read_text()
    finally:
        queue.close()


def test_recovered_mp3_result_auditions_exact_decoded_interval(
    qtbot: QtBot, tmp_path: Path
) -> None:
    drive = demonstration_drive(
        read_latency=0,
        faults=(
            # The second ordinary read of the first block differs from the first.
            ReadFault(2, FaultKind.CORRUPT, corrupt_frames=(3000,), disc_relative=True),
        ),
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(quality=RecoveryQuality.LOW),
            use_accuraterip=False,
        ),
        encodings=(MP3,),
    )
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    (audition,) = saved_auditions(result, plan)
    assert audition.path.suffix == ".mp3"
    assert audition.suspicious
    original = audition.path.read_bytes()
    decoded = decode(audition.path)
    source = FileSource.inspect(audition.path)
    pieces = bytearray()
    source.stream(
        (region(47, 811), region(source.frames - 31, source.frames)),
        CancellationToken(),
        pieces.extend,
    )
    assert pieces == decoded[47 * 4 : 811 * 4] + decoded[-31 * 4 :]

    with player(qtbot) as (service, outputs):
        dialog = AuditionDialog((audition,), service)
        qtbot.addWidget(dialog)
        dialog.show()
        root = dialog.positions.topLevelItem(0)
        assert root is not None and root.child(0) is not None
        first_region = root.child(0)
        assert first_region is not None
        dialog.positions.setCurrentItem(first_region)
        dialog.play_button.click()
        qtbot.waitUntil(lambda: bool(outputs) and not service.busy, timeout=15000)
        selected = audition.suspicious[0]
        assert bytes(outputs[0].pcm) == decoded[selected.start * 4 : selected.end * 4]
        assert not dialog.message.text()
        dialog.accept()
    assert audition.path.read_bytes() == original


def test_silent_mp3_receipt_reports_codec_kind_without_inventing_difference(
    tmp_path: Path,
) -> None:
    source = tmp_path / "Silence.wav"
    write_audio(source, bytes(44100 * 4))
    token = CancellationToken()
    plan = prepare_conversion((source,), tmp_path, ConversionOptions((MP3,)), token)
    queue = EncodingQueue(database=tmp_path / "queue.sqlite3")
    try:
        result = run_conversion(plan, queue, token)
        assert result.status == "Completed", result.error
        task = result.tasks[0]
        assert task.validation is not None
        assert task.validation.kind == ValidationKind.LOSSY_AUDIO
        assert task.validation.decoded.sha256 == task.request.source.digest.sha256
        receipt = (plan.directory / "conversion.log").read_text()
        assert "Lossy output validated" in receipt
        assert "decoded samples differ from the source" not in receipt
        assert "Output decoded PCM matches the validated input" not in receipt
    finally:
        queue.close()


def test_menu_mp3_conversion_and_decompression_preserve_distinct_pcm_checksums(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from support.encoding import pcm

    original = tmp_path / "Original.wav"
    write_audio(original, pcm(22050))
    original_bytes = original.read_bytes()
    selected = original
    filters = []

    def select_files(*args: object) -> tuple[list[str], str]:
        filters.append(str(args[-1]))
        return [str(selected)], ""

    settings = Preferences(tmp_path / "current.cfg")
    settings.update({}, outputs=(MP3,))
    window = MainWindow(settings=settings)
    qtbot.addWidget(window)
    window.show()
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.convert_audio.QFileDialog.getOpenFileNames",
        select_files,
    )
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.convert_audio.QFileDialog.getExistingDirectory",
        lambda *_: str(tmp_path),
    )
    try:
        assert window.controller.audio_drive is None
        validations = []
        decoded = encoded = b""
        for command in ("compress_wavs", "decompress"):
            assert window.menus.actions[command].isEnabled()
            window.menus.actions[command].trigger()
            assert window.active_dialog is None
            dialog = window.document_windows[-1]
            assert isinstance(dialog, ConvertAudioDialog)
            qtbot.waitUntil(lambda view=dialog: not view.busy and view.plan is not None)
            assert "*.mp3" in filters[-1]
            dialog.start_button.click()
            qtbot.waitUntil(
                lambda view=dialog: (
                    not view.busy and view.conversion_result is not None
                ),
                timeout=10000,
            )
            result = dialog.conversion_result
            assert result is not None and result.status == "Completed"
            (task,) = result.tasks
            validations.append(task.validation)
            if command == "compress_wavs":
                selected = task.request.destination
                encoded = selected.read_bytes()
                decoded = decode(selected)
                assert decoded != pcm(22050)
            else:
                assert task.request.source.path == selected
                assert (
                    task.request.source.digest.sha256
                    == hashlib.sha256(decoded).hexdigest()
                )
                assert read_audio(task.request.destination) == decoded
                assert selected.read_bytes() == encoded
            dialog.accept()
        assert validations[0] is not None and validations[1] is not None
        assert validations[0].kind == ValidationKind.LOSSY_AUDIO
        assert validations[1].kind == ValidationKind.IDENTICAL_PCM
        assert original.read_bytes() == original_bytes

        pair = iter((selected, original))
        comparison_filters = []

        def select_comparison(*args: object) -> tuple[str, str]:
            comparison_filters.append(str(args[-1]))
            return str(next(pair)), ""

        monkeypatch.setattr(
            "openaudiocopy.ui.workflows.compare_audio.QFileDialog.getOpenFileName",
            select_comparison,
        )
        window.menus.actions["compare_wavs"].trigger()
        comparison = window.active_dialog
        assert isinstance(comparison, CompareAudioDialog)
        comparison.detect.setChecked(False)
        qtbot.waitUntil(
            lambda: not comparison.busy and comparison.comparison is not None,
            timeout=10000,
        )
        assert len(comparison_filters) == 2
        assert all("*.mp3" in value for value in comparison_filters)
        assert comparison.comparison is not None
        assert not comparison.comparison.exact.identical
        assert "The files differ" in comparison.status.text()
        comparison.accept()
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


@pytest.mark.parametrize("mode", list(SplitMode))
def test_mp3_cue_splits_match_full_decode_at_every_gap_and_index(
    tmp_path: Path, mode: SplitMode
) -> None:
    from support.splitting import CUE, EXPECTED, PCM

    original = tmp_path / "image.wav"
    write_audio(original, PCM)
    token = CancellationToken()
    conversion = prepare_conversion(
        (original,), tmp_path, ConversionOptions((MP3,)), token
    )
    queue = EncodingQueue(database=tmp_path / "queue.sqlite3")
    try:
        converted = run_conversion(conversion, queue, token)
        assert converted.status == "Completed", converted.error
        source = converted.tasks[0].request.destination
        before = source.read_bytes()
        whole = decode(source)
        cue = source.with_suffix(".cue")
        cue.write_text(CUE.replace('"image.wav" WAVE', '"image.mp3" MP3'))
        plan = prepare_split(cue, tmp_path, SplitOptions(mode), token)
        result = run_split(plan, token)
        assert result.status == "Completed", result.error
        assert [read_audio(output.path) for output in result.outputs] == [
            whole[start * 2352 : end * 2352] for start, end in EXPECTED[mode]
        ]
        assert source.read_bytes() == before
        assert not list(result.directory.rglob("*.pcm"))
    finally:
        queue.close()
