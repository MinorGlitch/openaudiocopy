from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from splitting.test_split import write_audio

from openaudiocopy.application.conversion.job import run_conversion
from openaudiocopy.application.conversion.model import ConversionOptions
from openaudiocopy.application.conversion.prepare import prepare_conversion
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.model import SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.demo.catalog import ALBUMS, Scenario
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.cfg import decode_profile, encode_profile
from openaudiocopy.preferences.model import Profile
from openaudiocopy.ui.workflows.loudness import LoudnessDialog

from .test_scanner import tone


def test_virtual_extraction_uses_album_scanning_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    workspace = open_workspace(tmp_path / "virtual", ALBUMS[1], Scenario.CLEAN)
    discovered = discover_drive_layout(workspace.drive, CancellationToken())
    drive = workspace.drive.with_layout(discovered.layout)
    (tmp_path / "output").mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path / "output",
        encodings=(OutputPreset(replay_gain=GainMode.ALBUM),),
        create_cue=True,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    tags = [dict(read_file_metadata(item.path).tags.values) for item in result.outputs]
    assert len(tags) == 2
    assert all("REPLAYGAIN_TRACK_GAIN" in values for values in tags)
    assert len({values["REPLAYGAIN_ALBUM_GAIN"] for values in tags}) == 1


def test_conversion_and_cue_split_scan_final_outputs(tmp_path: Path) -> None:
    source = tmp_path / "image.wav"
    write_audio(source, tone(1, 8192) + tone(1, 2048))
    token = CancellationToken()
    preset = OutputPreset(replay_gain=GainMode.ALBUM)
    cue = tmp_path / "image.cue"
    cue.write_text(
        'FILE "image.wav" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n'
        "TRACK 02 AUDIO\nINDEX 01 00:01:00\n"
    )
    split = prepare_split(
        cue, tmp_path, SplitOptions(SplitMode.WITH_GAPS, encodings=(preset,)), token
    )
    result = run_split(split, token)
    assert result.status == "Completed", result.error
    paths = tuple(item.path for item in result.outputs)
    first = [dict(read_file_metadata(path).tags.values) for path in paths]
    assert first[0]["REPLAYGAIN_TRACK_GAIN"] != first[1]["REPLAYGAIN_TRACK_GAIN"]
    assert first[0]["REPLAYGAIN_ALBUM_GAIN"] == first[1]["REPLAYGAIN_ALBUM_GAIN"]
    conversion = prepare_conversion(
        paths, tmp_path, ConversionOptions((preset,)), token
    )
    queue = EncodingQueue()
    try:
        converted = run_conversion(conversion, queue, token)
        assert converted.status == "Completed", converted.error
        for task, expected in zip(converted.tasks, first, strict=True):
            actual = dict(read_file_metadata(task.request.destination).tags.values)
            assert actual["REPLAYGAIN_TRACK_GAIN"] == expected["REPLAYGAIN_TRACK_GAIN"]
            assert actual["REPLAYGAIN_ALBUM_GAIN"] == expected["REPLAYGAIN_ALBUM_GAIN"]
    finally:
        queue.close()


def test_profile_roundtrip_and_scan_dialog(qtbot: QtBot, tmp_path: Path) -> None:
    preferences = Preferences()
    preferences.update({}, outputs=(OutputPreset(replay_gain=GainMode.ALBUM),))
    loaded = decode_profile(
        encode_profile(Profile("Test", outputs=preferences.output_presets))
    )
    assert loaded.outputs[0].replay_gain == GainMode.ALBUM
    path = tmp_path / "tone.wav"
    write_audio(path, tone(1))
    dialog = LoudnessDialog((path,), cache_path=tmp_path / "cache.sqlite3")
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.album.setChecked(True)
    dialog.scan_button.click()
    assert dialog.busy and not dialog.album.isEnabled()
    qtbot.waitUntil(lambda: not dialog.busy, timeout=5000)
    assert dialog.scan_result is not None
    assert dialog.scan_result.album is not None
    assert dialog.status.text() == "Scan complete"
    assert not dialog.write_button.isEnabled()
    assert not dialog.remove_button.isEnabled()
    dialog.close()


@pytest.mark.parametrize("album", [False, True])
def test_batch_measurements_have_a_cumulative_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, album: bool
) -> None:
    from openaudiocopy.application.loudness import scanning
    from openaudiocopy.audiofiles.loudness import scan_file

    paths = (tmp_path / "first.wav", tmp_path / "second.wav")
    for path in paths:
        write_audio(path, tone(1))
    size = len(scan_file(paths[0], CancellationToken()).measurement.energies)
    monkeypatch.setattr(scanning, "MAX_BLOCK_BYTES", size)
    with pytest.raises(ValueError, match="Batch loudness measurements"):
        scanning.scan_files(paths, CancellationToken(), album=album)
