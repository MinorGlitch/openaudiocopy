"""File splitting compared with independently addressed PCM, without a drive."""

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from threading import Event

import pytest
from pytestqt.qtbot import QtBot
from support.audio import read_audio, write_audio
from support.grids import all_pairs
from support.oracles.processing import reference_normalize, reference_trim
from support.splitting import EXPECTED, PCM, fixture
from support.windows import make_window

from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.model import SplitOptions, SplitProgress
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.export import split_cue
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.cue.parser import parse_cue
from openaudiocopy.core.cue.planning import SplitLayout, plan_split
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.normalization import NormalizationSettings
from openaudiocopy.core.models.processing import PcmProcessing
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.flac import encode_flac, resolve_encoder
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.publication import Publications
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.outputs.cue import render_cue
from openaudiocopy.ui.workflows.split_audio import SplitAudioDialog


@pytest.mark.parametrize(
    ("mode", "arrangement", "compressed"),
    all_pairs(
        list(SplitMode),
        ["single", "corrected", "noncompliant"],
        [False, True],
    ),
)
def test_all_gap_modes_and_file_arrangements(
    tmp_path: Path, mode: SplitMode, arrangement: str, compressed: bool
) -> None:
    cue = fixture(tmp_path, arrangement, flac=compressed)
    source_hashes = {
        path: hashlib.sha256(path.read_bytes()).digest() for path in tmp_path.iterdir()
    }
    options = SplitOptions(mode, encodings=(OutputPreset(),) if compressed else ())
    token = CancellationToken()
    plan = prepare_split(cue, tmp_path, options, token)
    result = run_split(plan, token)
    assert result.status == "Completed", result.error
    expected = [PCM[start * 2352 : end * 2352] for start, end in EXPECTED[mode]]
    assert [read_audio(output.path) for output in result.outputs] == expected
    assert len(result.cue_sheets) == 1
    rewritten = parse_cue(result.cue_sheets[0].read_bytes())
    assert len(rewritten.tracks) == 2
    assert tuple(tag for tag in rewritten.tracks[0].tags if tag[0] == "ISRC") == (
        ("ISRC", "GBABC2600001"),
    )
    assert rewritten.tags == (
        ("GENRE", "Rock"),
        ("GENRE", "Alternative"),
        ("ALBUM", "An album"),
        ("ALBUMARTIST", "An artist"),
    )
    assert all(
        hashlib.sha256(path.read_bytes()).digest() == digest
        for path, digest in source_hashes.items()
    )
    assert not tuple(result.directory.glob(".work-*"))
    assert not tuple(result.directory.rglob("*.pcm"))
    report = json.loads((result.directory / "split.json").read_text())
    assert report["format"] == "openaudiocopy-cue-split"
    assert "drive" not in report


@pytest.mark.parametrize("mode", list(SplitMode))
def test_partial_final_sector_is_preserved(tmp_path: Path, mode: SplitMode) -> None:
    tail = bytes.fromhex("aabbccdd") * 3
    cue = fixture(tmp_path, "single", tail=tail)
    token = CancellationToken()
    plan = prepare_split(cue, tmp_path, SplitOptions(mode), token)
    result = run_split(plan, token)
    assert result.status == "Completed", result.error
    start, end = EXPECTED[mode][-1]
    assert read_audio(result.outputs[-1].path) == PCM[start * 2352 : end * 2352] + tail


def test_declared_gaps_do_not_invent_audio(tmp_path: Path) -> None:
    path = tmp_path / "album.cue"
    path.write_text(
        'FILE "a.wav" WAVE\n TRACK 01 AUDIO\n PREGAP 00:02:00\n'
        " INDEX 01 00:00:00\n POSTGAP 00:01:00\n"
    )
    write_audio(tmp_path / "a.wav", PCM)
    token = CancellationToken()
    plan = prepare_split(path, tmp_path, SplitOptions(SplitMode.CORRECTED), token)
    result = run_split(plan, token)
    assert result.status == "Completed", result.error
    assert read_audio(result.outputs[0].path) == PCM
    assert plan.warnings
    doc = parse_cue(result.cue_sheets[0].read_bytes())
    assert (doc.tracks[0].pregap, doc.tracks[0].postgap) == (150, 75)


def test_trimming_and_normalization_share_the_file_pipeline(tmp_path: Path) -> None:
    cue = tmp_path / "album.cue"
    cue.write_text('FILE "a.wav" WAVE\n TRACK 01 AUDIO\n INDEX 01 00:00:00\n')
    pcm = bytes(2352) + PCM + bytes(2352)
    write_audio(tmp_path / "a.wav", pcm)
    options = SplitOptions(
        SplitMode.WITH_GAPS,
        processing=PcmProcessing(
            normalization=NormalizationSettings(enabled=True), trim_silence=True
        ),
        create_cue=False,
    )
    token = CancellationToken()
    plan = prepare_split(cue, tmp_path, options, token)
    result = run_split(plan, token)
    assert result.status == "Completed", result.error
    assert read_audio(result.outputs[0].path) == reference_normalize(
        reference_trim(pcm)[0]
    )
    assert result.outputs[0].processing is not None
    assert result.outputs[0].processing.trim.leading_frames == 588


@pytest.mark.parametrize("stage", ["Checking source", "Splitting", "Writing WAV"])
def test_cancellation_keeps_inputs_and_no_partial_outputs(
    tmp_path: Path, stage: str
) -> None:
    cue = fixture(tmp_path, "single")
    token = CancellationToken()
    plan = prepare_split(cue, tmp_path, SplitOptions(SplitMode.INDICES), token)

    def progress(event: SplitProgress) -> None:
        if event.stage == stage:
            token.cancel()

    result = run_split(plan, token, progress)
    assert result.status == "Cancelled", result.error
    assert not result.outputs and not result.cue_sheets
    assert read_audio(tmp_path / "image.wav") == PCM
    assert not tuple(result.directory.glob(".work-*"))


def test_source_change_and_truncation_fail_before_publication(tmp_path: Path) -> None:
    cue = fixture(tmp_path, "single")
    token = CancellationToken()
    plan = prepare_split(cue, tmp_path, SplitOptions(SplitMode.CORRECTED), token)
    path = tmp_path / "image.wav"
    path.write_bytes(path.read_bytes()[:-4])
    result = run_split(plan, token)
    assert result.status == "Failed" and not result.outputs
    assert not result.directory.exists()
    with pytest.raises(ValueError, match="truncated"):
        prepare_split(cue, tmp_path, SplitOptions(SplitMode.CORRECTED), token)
    assert not result.directory.exists()


def test_file_metadata_fills_unknown_cue_names_and_disc_naming(tmp_path: Path) -> None:
    from openaudiocopy.core.models.naming import NamingSettings
    from openaudiocopy.encoding.metadata import read_metadata

    write_audio(
        tmp_path / "first.flac",
        PCM[: 6 * 2352],
        (
            ("ALBUM", "Shared album"),
            ("DISCNUMBER", "2/3"),
            ("TITLE", "File First"),
            ("ARTIST", "First artist"),
        ),
    )
    write_audio(
        tmp_path / "second.flac",
        PCM[6 * 2352 :],
        (
            ("TITLE", "File Second"),
            ("ARTIST", "Second artist"),
        ),
    )
    cue = tmp_path / "album.cue"
    cue.write_text(
        'FILE "first.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n'
        'FILE "second.flac" WAVE\nTRACK 02 AUDIO\nINDEX 01 00:00:00\n'
    )
    token = CancellationToken()
    plan = prepare_split(
        cue,
        tmp_path,
        SplitOptions(
            SplitMode.WITH_GAPS,
            naming=NamingSettings(folder="%cdnumber% of %totalcds% - %albumtitle%"),
            encodings=(OutputPreset(),),
        ),
        token,
    )
    assert plan.directory.name == "2 of 3 - Shared album"
    result = run_split(plan, token)
    assert result.status == "Completed", result.error
    assert [p.path.name for p in result.outputs] == [
        "01 - File First.flac",
        "02 - File Second.flac",
    ]
    assert ("ARTIST", "First artist") in read_metadata(result.outputs[0].path).tags
    assert ("ARTIST", "Second artist") in read_metadata(result.outputs[1].path).tags


def _stamp(sectors: int) -> str:
    return f"{sectors // 4500:02d}:{sectors // 75 % 60:02d}:{sectors % 75:02d}"


def _audio(
    layout: SplitLayout, sources: dict[str, tuple[int, ...]]
) -> list[tuple[int, ...]]:
    return [
        tuple(
            frame
            for piece in file.pieces
            for frame in sources[piece.filename][piece.region.start : piece.region.end]
        )
        for file in layout.files
    ]


@pytest.mark.parametrize("mode", list(SplitMode))
def test_stored_first_pregap_in_its_own_file_and_rewritten_cue_roundtrip(
    mode: SplitMode,
) -> None:
    # The first stored pregap occupies an entire separate file. This also checks
    # FILE changing inside TRACK 01 before its INDEX 01, without synthetic audio.
    text = """TITLE "Album"
PERFORMER "Artist"
FILE "pregap.wav" WAVE
 TRACK 01 AUDIO
 TITLE "First"
 INDEX 00 00:00:00
FILE "program.wav" WAVE
 INDEX 01 00:00:00
 INDEX 02 00:00:02
 TRACK 02 AUDIO
 TITLE "Second"
 INDEX 00 00:00:04
 INDEX 01 00:00:06
 INDEX 02 00:00:08
"""
    source = tuple(range(12 * 588))
    inputs = {"pregap.wav": source[: 2 * 588], "program.wav": source[2 * 588 :]}
    document = parse_cue(text.encode())
    layout = plan_split(
        document, {name: len(data) for name, data in inputs.items()}, mode
    )
    intervals = {
        SplitMode.WITH_GAPS: ((2, 8), (8, 12)),
        SplitMode.CORRECTED: ((0, 6), (6, 12)),
        SplitMode.WITHOUT_GAPS: ((2, 6), (8, 12)),
        SplitMode.INDICES: ((0, 2), (2, 4), (4, 6), (6, 8), (8, 10), (10, 12)),
    }[mode]
    expected = [source[start * 588 : end * 588] for start, end in intervals]
    assert _audio(layout, inputs) == expected

    rewritten = parse_cue(render_cue(split_cue(document, layout, "split.cue")).encode())
    generated = {
        item.output.filename: data
        for item, data in zip(layout.files, expected, strict=True)
    }
    resplit = plan_split(
        rewritten, {name: len(data) for name, data in generated.items()}, mode
    )
    assert _audio(resplit, generated) == expected


def test_generated_index_cue_with_more_than_one_hundred_files_can_be_imported() -> None:
    text = 'FILE "image.wav" WAVE\n'
    for number in range(1, 52):
        text += (
            f"TRACK {number:02d} AUDIO\n"
            f" INDEX 00 {_stamp((number - 1) * 2)}\n"
            f" INDEX 01 {_stamp((number - 1) * 2 + 1)}\n"
        )
    document = parse_cue(text.encode())
    layout = plan_split(document, {"image.wav": 102 * 588}, SplitMode.INDICES)
    assert len(layout.files) == 102
    rewritten = render_cue(split_cue(document, layout, "split.cue"))

    imported = parse_cue(rewritten.encode())
    assert len(imported.files) == 102
    assert len(imported.tracks) == 51


@pytest.mark.parametrize(
    "declaration", ['SONGWRITER "Album Composer"', 'REM COMPOSER "Album Composer"']
)
def test_rewritten_cue_preserves_album_composer(declaration: str) -> None:
    text = (
        declaration + '\nFILE "image.wav" WAVE\n TRACK 01 AUDIO\n INDEX 01 00:00:00\n'
    )
    document = parse_cue(text.encode())
    assert document.tags == (("COMPOSER", "Album Composer"),)
    layout = plan_split(document, {"image.wav": 588}, SplitMode.CORRECTED)

    rewritten = parse_cue(render_cue(split_cue(document, layout, "split.cue")).encode())
    assert rewritten.tags == document.tags


@pytest.mark.parametrize("mode", list(SplitMode))
def test_partial_tail_in_first_file_is_never_silently_removed(mode: SplitMode) -> None:
    # CUE positions are sector-aligned within their own files, but the first file
    # has three additional complete stereo frames. The split audio retains them.
    text = """FILE "first.wav" WAVE
 TRACK 01 AUDIO
 INDEX 01 00:00:00
FILE "second.wav" WAVE
 TRACK 02 AUDIO
 INDEX 01 00:00:00
"""
    inputs = {
        "first.wav": tuple(range(588 + 3)),
        "second.wav": tuple(range(2000, 2588)),
    }
    layout = plan_split(
        parse_cue(text.encode()),
        {name: len(data) for name, data in inputs.items()},
        mode,
    )
    assert _audio(layout, inputs) == list(inputs.values())


@pytest.mark.parametrize("mode", list(SplitMode))
def test_declared_gaps_preserve_metadata_without_creating_pcm(mode: SplitMode) -> None:
    text = """FILE "image.wav" WAVE
 TRACK 01 AUDIO
 PREGAP 00:02:00
 INDEX 01 00:00:00
 INDEX 02 00:00:01
 POSTGAP 00:01:00
"""
    source = tuple(range(2 * 588 + 7))
    document = parse_cue(text.encode())
    layout = plan_split(document, {"image.wav": len(source)}, mode)
    extracted = _audio(layout, {"image.wav": source})
    assert tuple(frame for output in extracted for frame in output) == source

    rewritten = parse_cue(render_cue(split_cue(document, layout, "split.cue")).encode())
    assert rewritten.tracks[0].pregap == 150
    assert rewritten.tracks[0].postgap == 75


@pytest.mark.parametrize(
    "indices",
    [
        "INDEX 01 00:00:02",  # Program begins exactly at EOF.
        "INDEX 00 00:00:03\n INDEX 01 00:00:03",  # Both beyond EOF.
        "INDEX 01 00:00:00\n INDEX 02 00:00:00",  # Empty program index.
    ],
)
def test_positions_that_cannot_describe_program_audio_fail(indices: str) -> None:
    document = parse_cue(
        ('FILE "image.wav" WAVE\n TRACK 01 AUDIO\n ' + indices).encode()
    )
    with pytest.raises(ValueError):
        plan_split(document, {"image.wav": 2 * 588}, SplitMode.INDICES)


def test_zero_length_stored_pregap_is_omitted_without_losing_audio() -> None:
    document = parse_cue(
        b'FILE "image.wav" WAVE\n TRACK 01 AUDIO\n'
        b" INDEX 00 00:00:00\n INDEX 01 00:00:00\n INDEX 02 00:00:01\n"
    )
    source = tuple(range(2 * 588))
    layout = plan_split(document, {"image.wav": len(source)}, SplitMode.INDICES)
    assert len(layout.files) == 2
    assert _audio(layout, {"image.wav": source}) == [source[:588], source[588:]]
    rewritten = parse_cue(render_cue(split_cue(document, layout, "split.cue")).encode())
    assert [index.number for index in rewritten.tracks[0].indices] == [1, 2]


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
            encodings=(
                OutputPreset(identifier="one"),
                OutputPreset(identifier="two", folder="Two"),
            ),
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
        assert not tuple(tmp_path.rglob("*-split.cue"))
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
        # The first preset's sheet lies beside the kept WAV files; the second
        # preset's in its own folder below the destination.
        assert {path.parent for path in tmp_path.rglob("*-split.cue")} == {
            result.directory,
            tmp_path / "Two",
        }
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
