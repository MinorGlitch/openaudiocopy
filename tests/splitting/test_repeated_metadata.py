"""Native repeated values survive splitting independently of display text."""

from pathlib import Path

import pytest
from splitting.test_split import PCM, read_audio, write_audio

from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.metadata import resolve_metadata
from openaudiocopy.application.splitting.model import MetadataPreference, SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.cue.parser import parse_cue
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.tags import TagValues, overlay_tags
from openaudiocopy.encoding.metadata import read_metadata

SOURCE_TAGS = (
    ("ARTIST", "Artist One"),
    ("ARTIST", "Artist Two"),
    ("COMPOSER", "Composer One"),
    ("COMPOSER", "Composer Two"),
    ("COMPOSER", "Composer One"),
    ("ALBUMARTIST", "Album Artist One"),
    ("ALBUMARTIST", "Album Artist Two"),
)
EXPECTED_INTERVALS = {
    SplitMode.WITH_GAPS: ((2, 12),),
    SplitMode.CORRECTED: ((0, 12),),
    SplitMode.WITHOUT_GAPS: ((2, 12),),
    SplitMode.INDICES: ((0, 2), (2, 6), (6, 12)),
}


def values(tags: TagValues, key: str) -> tuple[str, ...]:
    return tuple(value for name, value in tags if name == key)


@pytest.mark.parametrize("mode", list(SplitMode))
@pytest.mark.parametrize("create_cue", [False, True])
@pytest.mark.parametrize("cue_override", [False, True])
def test_encoded_splits_preserve_repeated_values(
    tmp_path: Path, mode: SplitMode, create_cue: bool, cue_override: bool
) -> None:
    write_audio(tmp_path / "source.flac", PCM, SOURCE_TAGS)
    text = 'FILE "source.flac" WAVE\nTRACK 01 AUDIO\n'
    if cue_override:
        text += 'PERFORMER "CUE artist"\nSONGWRITER "CUE composer"\n'
    text += "INDEX 00 00:00:00\nINDEX 01 00:00:02\nINDEX 02 00:00:06\n"
    cue = tmp_path / "source.cue"
    cue.write_text(text)
    token = CancellationToken()
    plan = prepare_split(
        cue,
        tmp_path,
        SplitOptions(
            mode,
            encodings=(OutputPreset(),),
            create_cue=create_cue,
            metadata_preference=MetadataPreference.CUE,
        ),
        token,
    )
    result = run_split(plan, token)

    assert result.status == "Completed", result.error
    assert bool(result.cue_sheets) == create_cue
    assert [read_audio(output.path) for output in result.outputs] == [
        PCM[start * 2352 : end * 2352] for start, end in EXPECTED_INTERVALS[mode]
    ]
    expected_tags = SOURCE_TAGS
    if cue_override:
        expected_tags = overlay_tags(
            expected_tags, (("ARTIST", "CUE artist"), ("COMPOSER", "CUE composer"))
        )
    for output in result.outputs:
        tags = read_metadata(output.path).tags
        for key in ("ARTIST", "COMPOSER", "ALBUMARTIST"):
            assert values(tags, key) == values(expected_tags, key)


@pytest.mark.parametrize(
    ("declarations", "artist", "composer"),
    [
        (
            "",
            ("Artist One", "Artist Two"),
            ("Composer One", "Composer Two", "Composer One"),
        ),
        (
            'PERFORMER "CUE artist"\n',
            ("CUE artist",),
            ("Composer One", "Composer Two", "Composer One"),
        ),
        (
            'PERFORMER "Artist One; Artist Two"\n',
            ("Artist One; Artist Two",),
            ("Composer One", "Composer Two", "Composer One"),
        ),
        (
            'SONGWRITER "CUE composer"\n',
            ("Artist One", "Artist Two"),
            ("CUE composer",),
        ),
        (
            'REM COMPOSER "CUE One"\nREM COMPOSER "CUE Two"\n',
            ("Artist One", "Artist Two"),
            ("CUE One", "CUE Two"),
        ),
    ],
)
def test_cue_overrides_only_explicit_native_fields(
    declarations: str, artist: tuple[str, ...], composer: tuple[str, ...]
) -> None:
    document = parse_cue(
        (
            'FILE "source.flac" WAVE\nTRACK 01 AUDIO\n'
            + declarations
            + "INDEX 01 00:00:00\n"
        ).encode()
    )
    resolved = resolve_metadata(
        document, {"source.flac": SOURCE_TAGS}, preference=MetadataPreference.CUE
    )
    track = resolved.tracks[0]
    tags = overlay_tags(resolved.tags, track.tags)

    assert values(tags, "ARTIST") == artist
    assert values(tags, "COMPOSER") == composer
    assert track.performer == "; ".join(artist)
    assert track.composer == "; ".join(composer)


def test_overrides_do_not_spread_to_other_source_tracks() -> None:
    document = parse_cue(
        b'FILE "first.flac" WAVE\nTRACK 01 AUDIO\n'
        b'PERFORMER "CUE artist"\nSONGWRITER "CUE composer"\nINDEX 01 00:00:00\n'
        b'FILE "second.flac" WAVE\nTRACK 02 AUDIO\nINDEX 01 00:00:00\n'
    )
    resolved = resolve_metadata(
        document,
        {"first.flac": SOURCE_TAGS, "second.flac": SOURCE_TAGS},
        preference=MetadataPreference.CUE,
    )
    first, second = (
        overlay_tags(resolved.tags, track.tags) for track in resolved.tracks
    )
    assert values(first, "ARTIST") == ("CUE artist",)
    assert values(first, "COMPOSER") == ("CUE composer",)
    for key in ("ARTIST", "COMPOSER"):
        assert values(second, key) == values(SOURCE_TAGS, key)


def test_global_cue_fields_override_only_their_native_keys() -> None:
    document = parse_cue(
        b'PERFORMER "CUE album artist"\n'
        b'REM COMPOSER "CUE One"\nREM COMPOSER "CUE Two"\n'
        b'FILE "source.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n'
    )
    resolved = resolve_metadata(
        document, {"source.flac": SOURCE_TAGS}, preference=MetadataPreference.CUE
    )
    tags = overlay_tags(resolved.tags, resolved.tracks[0].tags)

    assert values(tags, "ALBUMARTIST") == ("CUE album artist",)
    assert values(tags, "COMPOSER") == ("CUE One", "CUE Two")
    assert values(tags, "ARTIST") == values(SOURCE_TAGS, "ARTIST")
