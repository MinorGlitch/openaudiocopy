"""Metadata choice survives real export/reimport jobs without display guessing."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from splitting.test_repeated_metadata import values
from splitting.test_split import PCM, read_audio, write_audio

from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.metadata import resolve_metadata
from openaudiocopy.application.splitting.model import MetadataPreference, SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.application.splitting.warnings import wave_metadata_warnings
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.cue.parser import parse_cue
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.tags import TagValues, overlay_tags
from openaudiocopy.encoding.metadata import read_metadata

ALBUM_TAGS = (
    ("ALBUM", "Embedded album"),
    ("ALBUMARTIST", "Ensemble One"),
    ("ALBUMARTIST", "Ensemble; Literal"),
    ("ALBUMARTIST", "Ensemble One"),
    ("COMPOSER", "Composer One"),
    ("COMPOSER", "Composer Two"),
    ("GENRE", "First genre"),
    ("GENRE", "Second genre"),
)


def track_tags(number: int) -> TagValues:
    return ALBUM_TAGS + (
        ("TITLE", f"Embedded title {number}"),
        ("ARTIST", f"Artist {number}"),
        ("ARTIST", "Artist; Literal"),
        ("ARTIST", f"Artist {number}"),
    )


def tagged_sources(tmp_path: Path, count: int = 1) -> Path:
    text = 'TITLE "CUE album"\nPERFORMER "CUE album artist"\n'
    for number in range(1, count + 1):
        write_audio(tmp_path / f"source{number}.flac", PCM, track_tags(number))
        text += (
            f'FILE "source{number}.flac" WAVE\nTRACK {number:02d} AUDIO\n'
            f'TITLE "CUE title {number}"\nPERFORMER "CUE artist"\n'
            'REM GENRE "CUE genre"\n'
            "INDEX 00 00:00:00\nINDEX 01 00:00:02\nINDEX 02 00:00:06\n"
        )
    cue = tmp_path / "source.cue"
    cue.write_text(text)
    return cue


@pytest.mark.parametrize("mode", list(SplitMode))
@pytest.mark.parametrize("count", [1, 2])
def test_repeated_artists_survive_two_real_splits(
    tmp_path: Path, mode: SplitMode, count: int
) -> None:
    cue = tagged_sources(tmp_path, count)
    options = SplitOptions(mode, encodings=(OutputPreset(),))
    token = CancellationToken()
    first = prepare_split(cue, tmp_path, options, token)
    result = run_split(first, token)
    assert result.status == "Completed", result.error

    text = result.cue_sheets[0].read_text()
    assert "REM ARTIST" not in text and "REM ALBUMARTIST" not in text
    second = prepare_split(result.cue_sheets[0], tmp_path, options, token)
    repeated = run_split(second, token)
    assert repeated.status == "Completed", repeated.error

    for plan, job in ((first, result), (second, repeated)):
        assert plan.document.album.title == "Embedded album"
        assert [t.title for t in plan.document.tracks] == [
            f"Embedded title {number}" for number in range(1, count + 1)
        ]
        for file, output in zip(plan.layout.output.files, job.outputs, strict=True):
            number = file.spans[0].track_number
            expected = track_tags(number)
            actual = read_metadata(output.path).tags
            for key in {key for key, _ in expected}:
                assert values(actual, key) == values(expected, key)
        receipt = json.loads((job.directory / "split.json").read_text())
        assert receipt["metadata_preference"] == "embedded"

    expected_pcm = []
    for number in range(1, count + 1):
        if mode == SplitMode.INDICES:
            intervals = ((0, 2), (2, 6), (6, 12))
        elif mode == SplitMode.CORRECTED:
            intervals = ((0, 12),)
        else:
            intervals = ((2, 12),)
        parts = [PCM[start * 2352 : end * 2352] for start, end in intervals]
        if mode == SplitMode.WITH_GAPS and number < count:
            parts[-1] += PCM[: 2 * 2352]
        expected_pcm.extend(parts)
    for job in (result, repeated):
        assert [read_audio(output.path) for output in job.outputs] == expected_pcm


@pytest.mark.parametrize("mode", list(SplitMode))
def test_explicit_cue_preference_can_apply_edits_after_reimport(
    tmp_path: Path, mode: SplitMode
) -> None:
    cue = tagged_sources(tmp_path)
    token = CancellationToken()
    options = SplitOptions(mode, encodings=(OutputPreset(),))
    result = run_split(prepare_split(cue, tmp_path, options, token), token)
    assert result.status == "Completed", result.error
    exported = result.cue_sheets[0]
    text = exported.read_text()
    text = text.replace(
        'PERFORMER "Ensemble One; Ensemble; Literal; Ensemble One"',
        'PERFORMER "Edited album; one value"',
    ).replace(
        'PERFORMER "Artist 1; Artist; Literal; Artist 1"',
        'PERFORMER "Edited artist; one value"',
    )
    exported.write_text(text)

    overridden = replace(options, metadata_preference=MetadataPreference.CUE)
    plan = prepare_split(exported, tmp_path, overridden, token)
    second = run_split(plan, token)
    assert second.status == "Completed", second.error
    for output in second.outputs:
        tags = read_metadata(output.path).tags
        assert values(tags, "ALBUMARTIST") == ("Edited album; one value",)
        assert values(tags, "ARTIST") == ("Edited artist; one value",)
        assert values(tags, "COMPOSER") == ("Composer One", "Composer Two")
    assert [read_audio(o.path) for o in second.outputs] == [
        read_audio(o.path) for o in result.outputs
    ]


@pytest.mark.parametrize("preference", list(MetadataPreference))
def test_shared_image_scope_and_missing_fields(preference: MetadataPreference) -> None:
    cue = parse_cue(
        b'TITLE "CUE album"\n'
        b'FILE "image.flac" WAVE\nTRACK 01 AUDIO\nTITLE "First"\n'
        b'PERFORMER "CUE soloist"\nINDEX 01 00:00:00\n'
        b'TRACK 02 AUDIO\nTITLE "Second"\nINDEX 01 00:00:06\n'
    )
    tags = ALBUM_TAGS + (("ARTIST", "Image artist"), ("TITLE", "Image title"))
    resolved = resolve_metadata(cue, {"image.flac": tags}, preference=preference)
    first, second = (overlay_tags(resolved.tags, t.tags) for t in resolved.tracks)
    assert values(first, "TITLE") == ("First",)
    assert values(second, "TITLE") == ("Second",)
    assert values(first, "ARTIST") == ("CUE soloist",)
    assert values(second, "ARTIST") == values(ALBUM_TAGS, "ALBUMARTIST")
    assert values(second, "COMPOSER") == values(ALBUM_TAGS, "COMPOSER")
    expected_album = (
        "CUE album" if preference == MetadataPreference.CUE else "Embedded album"
    )
    assert resolved.album.title == expected_album


@pytest.mark.parametrize("create_cue", [False, True])
def test_wave_metadata_loss_is_reported_before_output(
    tmp_path: Path, create_cue: bool
) -> None:
    cue = tagged_sources(tmp_path)
    options = SplitOptions(SplitMode.CORRECTED, create_cue=create_cue)
    token = CancellationToken()
    plan = prepare_split(cue, tmp_path, options, token)
    message = "\n".join(plan.warnings)
    assert "cannot preserve" in message
    assert "track artist" in message and "album artist" in message
    assert ("composer" in message) is not create_cue
    assert not plan.directory.exists()

    encoded = prepare_split(
        cue, tmp_path, replace(options, encodings=(OutputPreset(),)), token
    )
    assert not any("cannot preserve" in text for text in encoded.warnings)
    both = prepare_split(cue, tmp_path, replace(encoded.options, keep_wave=True), token)
    assert any("cannot preserve" in text for text in both.warnings)


def test_cue_warning_uses_actual_serialized_metadata(tmp_path: Path) -> None:
    tags = (("TITLE", 'Quoted "title"'), ("UNKNOWN_FIELD", "Original value"))
    write_audio(tmp_path / "source.flac", PCM, tags)
    cue = tmp_path / "source.cue"
    cue.write_text('FILE "source.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n')
    plan = prepare_split(
        cue, tmp_path, SplitOptions(SplitMode.CORRECTED), CancellationToken()
    )
    warning = "\n".join(plan.warnings)
    assert "track title" in warning and "unknown field" in warning
    assert all(pair in plan.encoding.metadata[0].tags.values for pair in tags)


def test_artwork_loss_is_reported_for_wave() -> None:
    text = 'FILE "source.wav" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n'
    document = resolve_metadata(parse_cue(text.encode()), {})
    assert wave_metadata_warnings(document, text, has_artwork=False) == ()
    assert (
        "cover artwork" in wave_metadata_warnings(document, text, has_artwork=True)[0]
    )
