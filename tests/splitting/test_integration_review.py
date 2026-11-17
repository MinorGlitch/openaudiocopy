"""Independent file-source, metadata and retry probes for CUE splitting."""

import json
from collections.abc import Callable
from pathlib import Path
from threading import Event

import pytest
from pytestqt.qtbot import QtBot
from splitting.test_split import PCM, fixture, read_audio, write_audio
from test_selected_extraction_ui import make_window

from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.model import SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.flac import encode_flac, resolve_encoder
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.publication import Publications
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.ui.workflows.split_audio import SplitAudioDialog


def tagged_flac(path: Path, pcm: bytes, tags: tuple[tuple[str, str], ...]) -> None:
    raw = path.with_suffix(".pcm")
    raw.write_bytes(pcm)
    digest = PcmChecksums()
    digest.update(pcm)
    cancel = CancellationToken()
    preset = OutputPreset()
    encode_flac(
        raw,
        path,
        digest.digest(),
        EncoderMetadata(tags),
        preset,
        resolve_encoder(preset, cancel),
        cancel,
        lambda *_: None,
    )
    raw.unlink()


def test_track_identifiers_do_not_spread_between_source_files(tmp_path: Path) -> None:
    first_tags = (
        ("ALBUM", "Shared album"),
        ("ISRC", "GBABC2600001"),
        ("MUSICBRAINZ_TRACKID", "first-recording"),
    )
    tagged_flac(tmp_path / "first.flac", PCM[: 6 * 2352], first_tags)
    tagged_flac(tmp_path / "second.flac", PCM[6 * 2352 :], ())
    cue = tmp_path / "album.cue"
    cue.write_text(
        'FILE "first.flac" WAVE\nTRACK 01 AUDIO\n'
        'TITLE "First"\nINDEX 01 00:00:00\n'
        'FILE "second.flac" WAVE\nTRACK 02 AUDIO\n'
        'TITLE "Second"\nINDEX 01 00:00:00\n'
    )
    cancel = CancellationToken()
    plan = prepare_split(
        cue,
        tmp_path,
        SplitOptions(SplitMode.WITH_GAPS, encodings=(OutputPreset(),)),
        cancel,
    )
    result = run_split(plan, cancel)
    assert result.status == "Completed", result.error
    first, second = (read_metadata(output.path).tags for output in result.outputs)
    assert ("ISRC", "GBABC2600001") in first
    assert ("MUSICBRAINZ_TRACKID", "first-recording") in first
    assert not any(key in ("ISRC", "MUSICBRAINZ_TRACKID") for key, _ in second)


def test_image_track_ids_do_not_identify_every_split_track(tmp_path: Path) -> None:
    cue = fixture(tmp_path, "single", flac=True)
    image = tmp_path / "image.flac"
    image.unlink()
    tagged_flac(
        image,
        PCM,
        (
            ("ISRC", "GBABC2600999"),
            ("MUSICBRAINZ_TRACKID", "image-recording"),
            ("MUSICBRAINZ_ALBUMID", "album-release"),
            ("BARCODE", "1234567890123"),
        ),
    )
    cancel = CancellationToken()
    plan = prepare_split(
        cue,
        tmp_path,
        SplitOptions(SplitMode.CORRECTED, encodings=(OutputPreset(),)),
        cancel,
    )
    result = run_split(plan, cancel)
    assert result.status == "Completed", result.error
    first, second = (read_metadata(output.path).tags for output in result.outputs)
    assert ("ISRC", "GBABC2600001") in first  # Explicit CUE track identifier.
    assert not any(key == "ISRC" for key, _ in second)
    for tags in (first, second):
        assert ("ISRC", "GBABC2600999") not in tags
        assert not any(key == "MUSICBRAINZ_TRACKID" for key, _ in tags)
        assert ("MUSICBRAINZ_ALBUMID", "album-release") in tags
        assert ("BARCODE", "1234567890123") in tags


def test_flac_source_md5_failure_is_caught_before_any_output(tmp_path: Path) -> None:
    cue = fixture(tmp_path, "single", flac=True)
    path = tmp_path / "image.flac"
    data = bytearray(path.read_bytes())
    data[26] ^= 1  # First byte of STREAMINFO's stored full-audio MD5.
    path.write_bytes(data)
    cancel = CancellationToken()
    plan = prepare_split(cue, tmp_path, SplitOptions(SplitMode.CORRECTED), cancel)
    result = run_split(plan, cancel)
    assert result.status == "Failed" and not result.outputs
    assert "MD5" in result.error
    assert not result.directory.exists()


def test_encoder_retry_keeps_one_pcm_file_and_late_cue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cue = fixture(tmp_path, "single")
    cancel = CancellationToken()
    plan = prepare_split(
        cue,
        tmp_path,
        SplitOptions(
            SplitMode.CORRECTED,
            encodings=(OutputPreset(identifier="one"), OutputPreset(identifier="two")),
            keep_wave=True,
        ),
        cancel,
    )
    original_publish = Publications.finish
    failed = True

    def publish(
        self: Publications, identifier: str, token: CancellationToken
    ) -> tuple[Path, ...]:
        if failed:
            raise OSError("Synthetic publication failure")
        return original_publish(self, identifier, token)

    monkeypatch.setattr(Publications, "finish", publish)
    queue = EncodingQueue(workers=2)
    try:
        result = run_split(plan, cancel, queue=queue)
        assert result.status == "Failed"
        assert len(result.outputs) == 2  # Valid WAV copies survive failed FLAC output.
        assert all(output.path.suffix == ".wav" for output in result.outputs)
        assert len(tuple(result.directory.rglob("*.pcm"))) == 2
        assert not tuple((result.directory / "one").glob("*.cue"))
        failed = False
        for identifier in result.encoding_tasks:
            queue.retry(identifier)
        snapshots = queue.wait(result.encoding_tasks, CancellationToken())
        assert all(item.status == EncodingStatus.COMPLETE for item in snapshots)
        for item in snapshots:
            expected = (
                PCM[: 6 * 2352]
                if item.request.track_numbers == (1,)
                else PCM[6 * 2352 :]
            )
            assert read_audio(item.request.destination) == expected
        assert len(tuple(result.directory.rglob("*.cue"))) == 2
        assert not tuple(result.directory.rglob("*.pcm"))
    finally:
        queue.close()


def test_wav_input_replacement_between_plan_and_run_is_rejected(tmp_path: Path) -> None:
    cue = fixture(tmp_path, "single")
    cancel = CancellationToken()
    plan = prepare_split(cue, tmp_path, SplitOptions(SplitMode.CORRECTED), cancel)
    source = tmp_path / "image.wav"
    source.unlink()
    write_audio(source, PCM)
    result = run_split(plan, cancel)
    assert result.status == "Failed" and not result.outputs
    assert "changed" in result.error
    assert not result.directory.exists()


@pytest.mark.parametrize("blocked_stream", [1, 2])
def test_shutdown_waits_for_split_source_cancellation(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    blocked_stream: int,
) -> None:
    cue = fixture(tmp_path, "single")
    window = make_window(qtbot, tmp_path)
    window.controller.clear_disc()
    entered, released = Event(), Event()
    stream_calls = 0
    original_stream = FileSource.stream

    def delayed_stream(
        source: FileSource,
        ranges: tuple[SampleRange, ...],
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None:
        nonlocal stream_calls
        stream_calls += 1
        if stream_calls == blocked_stream:
            entered.set()
            try:
                cancel.wait(10)
            finally:
                released.set()
        original_stream(source, ranges, cancel, consume)

    monkeypatch.setattr(FileSource, "stream", delayed_stream)
    dialog = SplitAudioDialog(
        cue,
        tmp_path,
        SplitMode.CORRECTED,
        window.controller.settings,
        window.controller.workspaces.current.encoders,
        window,
    )
    try:
        window.show_dialog(dialog)
        qtbot.waitUntil(lambda: not dialog.busy and dialog.plan is not None)
        assert dialog.plan is not None
        destination = dialog.plan.directory
        dialog.start_split()
        qtbot.waitUntil(entered.is_set)
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())
        assert released.is_set()
        assert window.active_dialog is None
        assert not window.controller.engine.busy
        assert not tuple(destination.rglob("*.wav"))
        assert not tuple(destination.rglob("*.pcm"))
        if blocked_stream == 1:
            assert not destination.exists()
        else:
            report = json.loads((destination / "split.json").read_text())
            assert report["result"]["status"] == "Cancelled"
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())
