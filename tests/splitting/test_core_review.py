"""Independent CUE round-trip probes for split geometry and metadata."""

import pytest

from openaudiocopy.core.cue.export import split_cue
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.cue.parser import parse_cue
from openaudiocopy.core.cue.planning import SplitLayout, plan_split
from openaudiocopy.outputs.cue import render_cue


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
