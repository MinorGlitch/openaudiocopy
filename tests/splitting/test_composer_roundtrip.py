"""Generated CUE metadata survives reimport and a second real split."""

from pathlib import Path

import pytest
from support.audio import read_audio, write_audio
from support.grids import all_pairs
from support.splitting import PCM

from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.model import SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.cue.parser import parse_cue
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.tags import TagValues, overlay_tags
from openaudiocopy.encoding.metadata import read_metadata

COMPOSERS = ("First", "Second; Literal", "First")


def composers(tags: TagValues) -> tuple[str, ...]:
    return tuple(value for key, value in tags if key == "COMPOSER")


@pytest.mark.parametrize(
    ("mode", "source", "encoded"),
    all_pairs(
        list(SplitMode),
        ["flac", "cue-album", "cue-track"],
        [False, True],
    ),
)
def test_composers_survive_export_reimport_and_encoding(
    tmp_path: Path, mode: SplitMode, source: str, encoded: bool
) -> None:
    declarations = "".join(f'REM COMPOSER "{value}"\n' for value in COMPOSERS)
    suffix = "flac" if source == "flac" else "wav"
    tags = tuple(("COMPOSER", value) for value in COMPOSERS)
    write_audio(tmp_path / f"source.{suffix}", PCM, tags if source == "flac" else ())
    text = declarations if source == "cue-album" else ""
    text += f'FILE "source.{suffix}" WAVE\nTRACK 01 AUDIO\n'
    if source == "cue-track":
        text += declarations
    text += "INDEX 00 00:00:00\nINDEX 01 00:00:02\nINDEX 02 00:00:06\n"
    cue = tmp_path / "source.cue"
    cue.write_text(text)
    token = CancellationToken()
    options = SplitOptions(mode, encodings=(OutputPreset(),) if encoded else ())
    plan = prepare_split(cue, tmp_path, options, token)
    result = run_split(plan, token)
    assert result.status == "Completed", result.error

    exported = parse_cue(result.cue_sheets[0].read_bytes())
    assert composers(overlay_tags(exported.tags, exported.tracks[0].tags)) == COMPOSERS
    second = prepare_split(result.cue_sheets[0], tmp_path, options, token)
    for metadata in second.encoding.metadata:
        assert composers(metadata.tags.values) == COMPOSERS
    repeated = run_split(second, token)
    assert repeated.status == "Completed", repeated.error
    assert [read_audio(output.path) for output in repeated.outputs] == [
        read_audio(output.path) for output in result.outputs
    ]
    if encoded:
        for output in result.outputs + repeated.outputs:
            assert composers(read_metadata(output.path).tags) == COMPOSERS


@pytest.mark.parametrize("mode", list(SplitMode))
def test_track_override_keeps_scope_after_cue_roundtrip(
    tmp_path: Path, mode: SplitMode
) -> None:
    write_audio(tmp_path / "source.wav", PCM)
    cue = tmp_path / "source.cue"
    cue.write_text(
        'REM COMPOSER "Album One"\nREM COMPOSER "Album Two"\n'
        'FILE "source.wav" WAVE\n'
        'TRACK 01 AUDIO\nTITLE "First"\nINDEX 01 00:00:00\n'
        'TRACK 02 AUDIO\nTITLE "Second"\n'
        'REM COMPOSER "Track One"\nREM COMPOSER "Track Two"\n'
        'REM COMPOSER "Track One"\n'
        "INDEX 00 00:00:04\nINDEX 01 00:00:06\nINDEX 02 00:00:09\n"
    )
    token = CancellationToken()
    options = SplitOptions(mode, encodings=(OutputPreset(),))
    result = run_split(prepare_split(cue, tmp_path, options, token), token)
    assert result.status == "Completed", result.error

    exported = parse_cue(result.cue_sheets[0].read_bytes())
    expected = {
        1: ("Album One", "Album Two"),
        2: ("Track One", "Track Two", "Track One"),
    }
    assert composers(exported.tracks[0].tags) == ()
    for track in exported.tracks:
        assert (
            composers(overlay_tags(exported.tags, track.tags)) == expected[track.number]
        )
    second = prepare_split(result.cue_sheets[0], tmp_path, options, token)
    for file in second.layout.output.files:
        assert (
            composers(second.encoding.tags_for(file).values)
            == expected[file.spans[0].track_number]
        )
