"""Independent uncertainty checks across track, file and index boundaries."""

from pathlib import Path

import pytest
from audio_codecs.helpers import decode, encode, pcm

from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.model import SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.emphasis import cue_emphasis
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.cue.parser import parse_cue
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset


@pytest.mark.parametrize("mode", list(SplitMode))
@pytest.mark.parametrize("state", [Emphasis.UNKNOWN, Emphasis.CONFLICT])
@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("two_files", [False, True])
def test_track_boundary_uncertainty_survives_audio_and_cue_roundtrip(
    tmp_path: Path,
    mode: SplitMode,
    state: Emphasis,
    compressed: bool,
    two_files: bool,
) -> None:
    audio = pcm(11760)
    if two_files:
        encode(
            tmp_path / "one.flac",
            OutputPreset(),
            audio[:23520],
            AudioTags((("PRE_EMPHASIS", "0"),)),
        )
        encode(
            tmp_path / "two.flac",
            OutputPreset(),
            audio[23520:],
            AudioTags((("PRE_EMPHASIS", state.value),)),
        )
        text = (
            'FILE "one.flac" WAVE\n TRACK 01 AUDIO\n'
            " INDEX 01 00:00:00\n INDEX 02 00:00:05\n"
            'FILE "two.flac" WAVE\n TRACK 02 AUDIO\n'
            " INDEX 00 00:00:00\n INDEX 01 00:00:02\n INDEX 02 00:00:05\n"
        )
    else:
        encode(
            tmp_path / "image.flac",
            OutputPreset(),
            audio,
            AudioTags(
                (
                    (
                        "OAC_EMPHASIS_RANGES",
                        f'[[0,5880,"absent"],[5880,11760,"{state.value}"]]',
                    ),
                )
            ),
        )
        text = (
            'FILE "image.flac" WAVE\n TRACK 01 AUDIO\n'
            " INDEX 01 00:00:00\n INDEX 02 00:00:05\n"
            " TRACK 02 AUDIO\n INDEX 00 00:00:10\n"
            " INDEX 01 00:00:12\n INDEX 02 00:00:15\n"
        )
    cue = tmp_path / "album.cue"
    cue.write_text(text)
    cancel = CancellationToken()
    encodings = (OutputPreset(write_tags=False),) if compressed else ()
    options = SplitOptions(mode, encodings=encodings)
    prepared = prepare_split(cue, tmp_path, options, cancel)
    expected = tuple(item.emphasis for item in prepared.encoding.metadata)
    assert any(r.status == state for spans in expected for r in spans)
    result = run_split(prepared, cancel)
    assert result.status == "Completed", result.error
    assert result.cue_sheets
    assert f'REM PRE_EMPHASIS "{state.value}"' in result.cue_sheets[0].read_text()

    reopened = prepare_split(result.cue_sheets[0], tmp_path, options, cancel)
    assert tuple(item.emphasis for item in reopened.encoding.metadata) == expected
    second = run_split(reopened, cancel)
    assert second.status == "Completed", second.error
    assert [decode(item.path) for item in result.outputs] == [
        decode(item.path) for item in second.outputs
    ]

    correction = prepare_split(
        result.cue_sheets[0],
        tmp_path,
        SplitOptions(mode, encodings=(OutputPreset(deemphasis=True),)),
        cancel,
    )
    failed = run_split(correction, cancel)
    assert failed.status == "Failed"
    assert "Resolve pre-emphasis" in failed.error


@pytest.mark.parametrize(
    ("declaration", "expected"),
    [
        ("", Emphasis.UNKNOWN),
        ("FLAGS PRE", Emphasis.PRESENT),
        ('REM PRE_EMPHASIS "0"', Emphasis.ABSENT),
        ('REM PRE_EMPHASIS "1"', Emphasis.PRESENT),
        ('REM PRE_EMPHASIS "conflict"', Emphasis.CONFLICT),
        ('REM DEEMPHASIS "50/15us"', Emphasis.CORRECTED),
    ],
)
def test_explicit_unknown_source_can_use_explicit_cue_declaration(
    declaration: str, expected: Emphasis
) -> None:
    cue = parse_cue(
        (
            'FILE "source.flac" WAVE\n TRACK 01 AUDIO\n '
            + declaration
            + "\n INDEX 01 00:00:00\n"
        ).encode()
    )
    _, regions = cue_emphasis(
        cue,
        {"source.flac": 5880},
        {"source.flac": AudioTags((("PRE_EMPHASIS", "unknown"),))},
    )
    assert regions == (EmphasisRegion(0, 5880, expected),)


def test_untagged_source_still_uses_cue_absence() -> None:
    cue = parse_cue(b'FILE "source.wav" WAVE\n TRACK 01 AUDIO\n INDEX 01 00:00:00\n')
    _, regions = cue_emphasis(cue, {"source.wav": 5880}, {"source.wav": AudioTags()})
    assert regions == (EmphasisRegion(0, 5880, Emphasis.ABSENT),)


@pytest.mark.parametrize("mode", [SplitMode.WITH_GAPS, SplitMode.WITHOUT_GAPS])
@pytest.mark.parametrize("retained", [Emphasis.UNKNOWN, Emphasis.ABSENT])
@pytest.mark.parametrize("compressed", [False, True])
def test_discarded_first_pregap_does_not_block_uniform_retained_audio(
    tmp_path: Path, mode: SplitMode, retained: Emphasis, compressed: bool
) -> None:
    discarded = Emphasis.ABSENT if retained == Emphasis.UNKNOWN else Emphasis.UNKNOWN
    source = tmp_path / "image.flac"
    audio = pcm(5880)
    encode(
        source,
        OutputPreset(),
        audio,
        AudioTags(
            (
                (
                    "OAC_EMPHASIS_RANGES",
                    f'[[0,2940,"{discarded.value}"],[2940,5880,"{retained.value}"]]',
                ),
            )
        ),
    )
    cue = tmp_path / "album.cue"
    cue.write_text(
        'FILE "image.flac" WAVE\n TRACK 01 AUDIO\n'
        " INDEX 00 00:00:00\n INDEX 01 00:00:05\n"
    )
    cancel = CancellationToken()
    encodings = (OutputPreset(write_tags=False),) if compressed else ()
    options = SplitOptions(mode, encodings=encodings)
    plan = prepare_split(cue, tmp_path, options, cancel)
    assert plan.encoding.metadata[0].emphasis == (EmphasisRegion(0, 2940, retained),)
    result = run_split(plan, cancel)
    assert result.status == "Completed", result.error
    assert decode(result.outputs[0].path) == audio[11760:]
    reopened = prepare_split(result.cue_sheets[0], tmp_path, options, cancel)
    assert reopened.encoding.metadata[0].emphasis == (
        EmphasisRegion(0, 2940, retained),
    )

    corrected = prepare_split(
        result.cue_sheets[0],
        tmp_path,
        SplitOptions(mode, encodings=(OutputPreset(deemphasis=True),)),
        cancel,
    )
    correction = run_split(corrected, cancel)
    if retained == Emphasis.UNKNOWN:
        assert correction.status == "Failed"
        assert "Resolve pre-emphasis" in correction.error
    else:
        assert correction.status == "Completed", correction.error
        assert decode(correction.outputs[0].path) == audio[11760:]
