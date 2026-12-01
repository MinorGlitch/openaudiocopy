"""CUE export consumes composer values, never their display projection."""

from pathlib import Path

import pytest
from support.outputs import image_drive

from openaudiocopy.core.cue.export import split_cue
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.cue.parser import parse_cue
from openaudiocopy.core.cue.planning import plan_split
from openaudiocopy.core.models.tags import TagValues, overlay_tags
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.outputs.cue import render_cue


@pytest.mark.parametrize(
    ("declaration", "expected"),
    [
        ('SONGWRITER "A; B"', (("COMPOSER", "A; B"),)),
        ('SONGWRITER ""', (("COMPOSER", ""),)),
        (
            'REM COMPOSER "First"\nREM COMPOSER "Second"\nREM COMPOSER "First"',
            (("COMPOSER", "First"), ("COMPOSER", "Second"), ("COMPOSER", "First")),
        ),
    ],
)
def test_parser_retains_explicit_values_without_metadata_resolution(
    declaration: str, expected: TagValues
) -> None:
    document = parse_cue(
        (
            'REM COMPOSER "Album"\nFILE "source.wav" WAVE\n'
            f"TRACK 01 AUDIO\n{declaration}\nINDEX 01 00:00:00\n"
        ).encode()
    )
    assert document.tracks[0].tags == expected
    assert document.tracks[0].composer == "; ".join(value for _, value in expected)
    layout = plan_split(document, {"source.wav": 588}, SplitMode.CORRECTED)
    exported = render_cue(split_cue(document, layout, "split.cue"))
    imported = parse_cue(exported.encode())

    assert imported.tracks[0].tags == expected
    assert overlay_tags(imported.tags, imported.tracks[0].tags) == expected


@pytest.mark.parametrize(
    ("display", "native", "expected"),
    [
        ("", (("COMPOSER", "One"), ("COMPOSER", "Two")), ("One", "Two")),
        ("One; Two", (("COMPOSER", "One"), ("COMPOSER", "Two")), ("One", "Two")),
        ("Edited", (("COMPOSER", "One"), ("COMPOSER", "Two")), ("Edited",)),
        ("One; Two", (), ("One; Two",)),
    ],
)
def test_extraction_cue_projects_composers_before_serialization(
    tmp_path: Path, display: str, native: TagValues, expected: tuple[str, ...]
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {1: "First", 2: "Second"},
        tmp_path,
        create_cue=True,
        composers={1: display},
        track_tags={1: native},
    )
    imported = parse_cue(render_cue(plan.output.cue_sheets[0]).encode())
    values = tuple(value for key, value in imported.tracks[0].tags if key == "COMPOSER")
    assert values == expected
