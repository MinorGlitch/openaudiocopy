"""Source precedence applies to semantic fields, including explicit empty values."""

from pathlib import Path

import pytest
from splitting.test_repeated_metadata import values
from splitting.test_split import PCM, read_audio, write_audio

from openaudiocopy.application.splitting.fields import normalize_fields
from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.metadata import resolve_metadata
from openaudiocopy.application.splitting.model import MetadataPreference, SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.cue.parser import parse_cue
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.core.models.tags import TagValues, overlay_tags
from openaudiocopy.encoding.metadata import read_metadata


@pytest.mark.parametrize("preference", list(MetadataPreference))
@pytest.mark.parametrize(
    "embedded",
    [
        (("YEAR", "2024"), ("DISCNUMBER", "2"), ("TOTALDISCS", "3")),
        (("DATE", "2024"), ("DISCNUMBER", "2/3")),
    ],
)
def test_alias_precedence_reaches_naming_cue_and_encoder(
    tmp_path: Path, preference: MetadataPreference, embedded: TagValues
) -> None:
    write_audio(tmp_path / "source.flac", PCM, embedded)
    cue = tmp_path / "source.cue"
    cue.write_text(
        'REM DATE "1990"\nREM TOTALDISCS "5"\n'
        'FILE "source.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n'
    )
    token = CancellationToken()
    options = SplitOptions(
        SplitMode.CORRECTED,
        encodings=(OutputPreset(),),
        metadata_preference=preference,
        naming=NamingSettings(folder="%year% - %cdnumber% of %totalcds%"),
    )
    plan = prepare_split(cue, tmp_path, options, token)
    year, total = (
        ("1990", "5") if preference == MetadataPreference.CUE else ("2024", "3")
    )
    assert plan.directory.name == f"{year} - 2 of {total}"
    result = run_split(plan, token)
    assert result.status == "Completed", result.error
    assert read_audio(result.outputs[0].path) == PCM

    exported = parse_cue(result.cue_sheets[0].read_bytes())
    for tags in (read_metadata(result.outputs[0].path).tags, exported.tags):
        assert values(tags, "DATE") == (year,)
        assert values(tags, "DISCTOTAL") == (total,)
        assert values(tags, "DISCNUMBER") == ("2",)
        assert not values(tags, "YEAR") and not values(tags, "TOTALDISCS")


@pytest.mark.parametrize("preference", list(MetadataPreference))
@pytest.mark.parametrize("scope", ["album", "track"])
def test_explicit_empty_cue_fields_are_not_absent(
    preference: MetadataPreference, scope: str
) -> None:
    declarations = 'TITLE ""\nPERFORMER ""\nSONGWRITER ""\n'
    text = declarations if scope == "album" else 'PERFORMER "Album default"\n'
    text += 'FILE "source.flac" WAVE\nTRACK 01 AUDIO\n'
    if scope == "track":
        text += declarations
    text += "INDEX 01 00:00:00\n"
    source = tuple(
        (key, "Embedded")
        for key in ("ALBUM", "ALBUMARTIST", "TITLE", "ARTIST", "COMPOSER")
    )
    resolved = resolve_metadata(
        parse_cue(text.encode()), {"source.flac": source}, preference=preference
    )
    tags = overlay_tags(resolved.tags, resolved.tracks[0].tags)
    keys = (
        ("ALBUM", "ALBUMARTIST", "COMPOSER")
        if scope == "album"
        else ("TITLE", "ARTIST", "COMPOSER")
    )
    for key in keys:
        expected = "" if preference == MetadataPreference.CUE else "Embedded"
        assert values(tags, key) == (expected,)


@pytest.mark.parametrize("mode", list(SplitMode))
@pytest.mark.parametrize("encoded", [False, True])
def test_empty_overrides_survive_export_and_a_second_split(
    tmp_path: Path, mode: SplitMode, encoded: bool
) -> None:
    source_tags = tuple(
        (key, "Embedded")
        for key in ("ALBUM", "ALBUMARTIST", "TITLE", "ARTIST", "COMPOSER")
    ) + (("DISCNUMBER", "2/3"), ("YEAR", "2024"))
    write_audio(tmp_path / "source.flac", PCM, source_tags)
    cue = tmp_path / "source.cue"
    cue.write_text(
        'TITLE ""\nPERFORMER ""\nSONGWRITER ""\n'
        'REM DATE ""\nREM TOTALDISCS ""\n'
        'FILE "source.flac" WAVE\nTRACK 01 AUDIO\n'
        'TITLE ""\nPERFORMER ""\nSONGWRITER ""\n'
        "INDEX 00 00:00:00\nINDEX 01 00:00:02\nINDEX 02 00:00:06\n"
    )
    options = SplitOptions(
        mode,
        encodings=(OutputPreset(),) if encoded else (),
        metadata_preference=MetadataPreference.CUE,
    )
    token = CancellationToken()
    plan = prepare_split(cue, tmp_path, options, token)
    result = run_split(plan, token)
    assert result.status == "Completed", result.error

    next_plan = prepare_split(result.cue_sheets[0], tmp_path, options, token)
    repeated = run_split(next_plan, token)
    assert repeated.status == "Completed", repeated.error
    for job in (result, repeated):
        exported = parse_cue(job.cue_sheets[0].read_bytes())
        tags = overlay_tags(exported.tags, exported.tracks[0].tags)
        for key in (
            "ALBUM",
            "ALBUMARTIST",
            "TITLE",
            "ARTIST",
            "COMPOSER",
            "DATE",
            "DISCTOTAL",
        ):
            assert values(tags, key) == ("",)
        if encoded:
            for output in job.outputs:
                tags = read_metadata(output.path).tags
                for key in (
                    "ALBUM",
                    "ALBUMARTIST",
                    "TITLE",
                    "ARTIST",
                    "COMPOSER",
                    "DATE",
                    "DISCTOTAL",
                ):
                    assert values(tags, key) == ("",)
    assert [read_audio(o.path) for o in result.outputs] == [
        read_audio(o.path) for o in repeated.outputs
    ]


@pytest.mark.parametrize("reverse", [False, True])
def test_aliases_within_one_source_have_consistent_priority(reverse: bool) -> None:
    tags = (
        ("YEAR", "2024"),
        ("DATE", "2024-05-06"),
        ("DATE", "2024-05-06"),
        ("TOTALDISCS", "9"),
        ("DISCTOTAL", "3"),
        ("DISCNUMBER", "2/3"),
        ("ARTIST", "First"),
        ("ARTIST", "Second; Literal"),
        ("ARTIST", "First"),
    )
    if reverse:
        tags = tuple(reversed(tags))
    normalized = normalize_fields(tags)
    assert values(normalized, "DATE") == ("2024-05-06", "2024-05-06")
    assert values(normalized, "DISCNUMBER") == ("2",)
    assert values(normalized, "DISCTOTAL") == ("3",)
    assert values(normalized, "ARTIST") == values(tags, "ARTIST")
    assert not values(normalized, "YEAR") and not values(normalized, "TOTALDISCS")


def test_inconsistent_totals_within_one_source_still_fail_validation() -> None:
    with pytest.raises(ValueError, match="Source disc totals disagree"):
        normalize_fields((("DISCNUMBER", "2/3"), ("TOTALDISCS", "4")))


def test_empty_preferred_alias_does_not_fall_back_to_another_spelling() -> None:
    tags = normalize_fields(
        (("YEAR", "2024"), ("DATE", ""), ("DISCNUMBER", "2/3"), ("DISCTOTAL", ""))
    )
    assert values(tags, "DATE") == ("",)
    assert values(tags, "DISCTOTAL") == ("",)


def test_track_clear_does_not_restore_album_defaults_or_clear_other_tracks(
    tmp_path: Path,
) -> None:
    write_audio(tmp_path / "source.wav", PCM)
    cue = tmp_path / "source.cue"
    cue.write_text(
        'PERFORMER "Album artist"\nSONGWRITER "Album composer"\n'
        'FILE "source.wav" WAVE\nTRACK 01 AUDIO\n'
        'TITLE ""\nPERFORMER ""\nSONGWRITER ""\nINDEX 01 00:00:00\n'
        "TRACK 02 AUDIO\nINDEX 01 00:00:06\n"
    )
    token = CancellationToken()
    options = SplitOptions(
        SplitMode.CORRECTED,
        naming=NamingSettings(track="%tracknr2% - %artist% - %composer% - %title%"),
    )
    plan = prepare_split(cue, tmp_path, options, token)
    first, second = plan.layout.output.files
    assert "Album" not in first.filename and "Track 01" not in first.filename
    assert "Album artist" in second.filename and "Album composer" in second.filename
    result = run_split(plan, token)
    assert result.status == "Completed", result.error

    repeated = prepare_split(result.cue_sheets[0], tmp_path, options, token)
    assert [file.filename for file in repeated.layout.output.files] == [
        first.filename,
        second.filename,
    ]
    one, two = (item.tags.values for item in repeated.encoding.metadata)
    assert (
        values(one, "TITLE")
        == values(one, "ARTIST")
        == values(one, "COMPOSER")
        == ("",)
    )
    assert values(two, "ARTIST") == ("Album artist",)
    assert values(two, "COMPOSER") == ("Album composer",)


@pytest.mark.parametrize("mode", list(SplitMode))
@pytest.mark.parametrize("encoded", [False, True])
def test_shared_empty_composer_survives_naming_and_resplitting(
    tmp_path: Path, mode: SplitMode, encoded: bool
) -> None:
    write_audio(tmp_path / "source.wav", PCM)
    cue = tmp_path / "source.cue"
    cue.write_text(
        'SONGWRITER ""\nFILE "source.wav" WAVE\n'
        'TRACK 01 AUDIO\nTITLE "First"\nSONGWRITER "Solo Composer"\n'
        "INDEX 01 00:00:00\nINDEX 02 00:00:03\n"
        'TRACK 02 AUDIO\nTITLE "Second"\nSONGWRITER ""\n'
        "INDEX 01 00:00:06\nINDEX 02 00:00:09\n"
    )
    options = SplitOptions(
        mode,
        naming=NamingSettings(track="%tracknr2% - %composer% - %title%"),
        encodings=(OutputPreset(),) if encoded else (),
    )
    if mode == SplitMode.INDICES:
        expected_stems = (
            "01.01 - Solo Composer - First",
            "01.02 - Solo Composer - First",
            "02.01 -  - Second",
            "02.02 -  - Second",
        )
        intervals = ((0, 3), (3, 6), (6, 9), (9, 12))
        composers = ("Solo Composer", "Solo Composer", "", "")
    else:
        expected_stems = ("01 - Solo Composer - First", "02 -  - Second")
        intervals = ((0, 6), (6, 12))
        composers = ("Solo Composer", "")
    expected_pcm = [PCM[start * 2352 : end * 2352] for start, end in intervals]

    token = CancellationToken()
    for _ in range(2):
        plan = prepare_split(cue, tmp_path, options, token)
        planned_stems = tuple(
            Path(file.filename).stem for file in plan.layout.output.files
        )
        assert planned_stems == expected_stems
        assert tuple(
            values(item.tags.values, "COMPOSER") for item in plan.encoding.metadata
        ) == tuple((composer,) for composer in composers)

        result = run_split(plan, token)
        assert result.status == "Completed", result.error
        assert tuple(output.path.stem for output in result.outputs) == expected_stems
        assert [read_audio(output.path) for output in result.outputs] == expected_pcm
        if encoded:
            assert tuple(
                values(read_metadata(output.path).tags, "COMPOSER")
                for output in result.outputs
            ) == tuple((composer,) for composer in composers)
        cue = result.cue_sheets[0]


@pytest.mark.parametrize("album_composer", [None, "", "Album composer"])
@pytest.mark.parametrize("clear_track", [False, True])
def test_composer_naming_does_not_borrow_first_track_values(
    tmp_path: Path, album_composer: str | None, clear_track: bool
) -> None:
    write_audio(tmp_path / "source.wav", PCM)
    text = ""
    if album_composer is not None:
        text += f'SONGWRITER "{album_composer}"\n'
    text += (
        'FILE "source.wav" WAVE\nTRACK 01 AUDIO\n'
        'SONGWRITER "Solo Composer"\nINDEX 01 00:00:00\nTRACK 02 AUDIO\n'
    )
    if clear_track:
        text += 'SONGWRITER ""\n'
    text += "INDEX 01 00:00:06\n"
    cue = tmp_path / "source.cue"
    cue.write_text(text)

    plan = prepare_split(
        cue,
        tmp_path,
        SplitOptions(
            SplitMode.CORRECTED,
            naming=NamingSettings(track="%tracknr2% - %composer% - %title%"),
        ),
        CancellationToken(),
    )
    expected = ""
    if not clear_track and album_composer is not None:
        expected = album_composer
    assert plan.layout.output.files[1].filename == f"02 - {expected} - Track 02.wav"


@pytest.mark.parametrize(
    ("source_key", "output_key", "token"),
    [("ALBUMARTIST", "ARTIST", "artist"), ("COMPOSER", "COMPOSER", "composer")],
)
def test_naming_does_not_borrow_first_source_metadata(
    tmp_path: Path, source_key: str, output_key: str, token: str
) -> None:
    write_audio(tmp_path / "first.flac", PCM[: 6 * 2352], ((source_key, "First only"),))
    write_audio(tmp_path / "second.flac", PCM[6 * 2352 :])
    cue = tmp_path / "source.cue"
    cue.write_text(
        'FILE "first.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n'
        'FILE "second.flac" WAVE\nTRACK 02 AUDIO\nINDEX 01 00:00:00\n'
    )
    cancel = CancellationToken()
    plan = prepare_split(
        cue,
        tmp_path,
        SplitOptions(
            SplitMode.CORRECTED,
            naming=NamingSettings(track=f"%tracknr2% - %{token}% - %title%"),
            encodings=(OutputPreset(),),
        ),
        cancel,
    )
    assert [file.filename for file in plan.layout.output.files] == [
        "01 - First only - Track 01.wav",
        "02 -  - Track 02.wav",
    ]

    result = run_split(plan, cancel)
    assert result.status == "Completed", result.error
    first, second = result.outputs
    assert first.path.name == "01 - First only - Track 01.flac"
    assert second.path.name == "02 -  - Track 02.flac"
    assert values(read_metadata(first.path).tags, output_key) == ("First only",)
    assert not values(read_metadata(second.path).tags, output_key)
    assert read_audio(first.path) + read_audio(second.path) == PCM
