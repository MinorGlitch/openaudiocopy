"""CUE metadata follows accepted native values without changing audio planning."""

from dataclasses import replace
from pathlib import Path

import pytest
from support.builders import plan_for
from support.outputs import image_drive

from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.output import (
    AlbumMetadata,
    CueMetadataSettings,
    OutputMode,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.outputs.cue import render_cue


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
@pytest.mark.parametrize("gaps", list(GapPolicy))
def test_cue_preserves_codes_and_repeated_supported_tags(
    tmp_path: Path, mode: OutputMode, gaps: GapPolicy
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {1: "First", 2: "Second"},
        tmp_path,
        ExtractionSettings(gap_policy=gaps),
        create_cue=True,
        output_mode=mode,
        album=AlbumMetadata("Album", "Ensemble"),
        performers={1: "First performer", 2: "Second performer"},
        composers={1: "One; Two", 2: "Three"},
        tags=AudioTags(
            values=(
                ("BARCODE", "1234567890123"),
                ("GENRE", "Jazz"),
                ("GENRE", "Fusion"),
                ("COMMENT", "Album note"),
            ),
        ),
        track_tags={
            1: (
                ("ISRC", "GBABC2600001"),
                ("COMPOSER", "One"),
                ("COMPOSER", "Two"),
                ("COMMENT", "First note"),
                ("COMMENT", "Second note"),
            ),
            2: (("ISRC", "GBABC2600002"),),
        },
    )
    text = "\n".join(render_cue(sheet) for sheet in plan.output.cue_sheets)
    assert "CATALOG 1234567890123\r\n" in text
    assert "    ISRC GBABC2600001\r\n" in text
    assert "    ISRC GBABC2600002\r\n" in text
    assert 'TITLE "Album"' in text and 'PERFORMER "Ensemble"' in text
    assert 'REM COMPOSER "One"' in text and 'REM COMPOSER "Two"' in text
    assert 'REM COMMENT "First note"' in text and 'REM COMMENT "Second note"' in text
    # EAC's header has one genre, and its comment names the writer.
    assert "REM GENRE Jazz\r\n" in text and "Fusion" not in text
    assert "Album note" not in text

    no_text = replace(plan, cue_metadata=CueMetadataSettings(include_text=False))
    text = "\n".join(render_cue(sheet) for sheet in no_text.output.cue_sheets)
    assert "TITLE " not in text and "PERFORMER " not in text and "COMPOSER " not in text
    assert "CATALOG 1234567890123\r\n" in text
    assert "    ISRC GBABC2600001\r\n" in text
    assert "REM GENRE Jazz\r\n" in text and "REM COMMENT " in text
    assert no_text.output.files == plan.output.files
    assert no_text.tracks == plan.tracks
    assert no_text.album == plan.album and no_text.tags == plan.tags
    assert no_text.output_directory == plan.output_directory
    assert no_text.total_work == plan.total_work


@pytest.mark.parametrize("field", ["include_text", "read_codes"])
@pytest.mark.parametrize("value", [0, 1, None, "yes"])
def test_cue_metadata_rejects_non_boolean_settings(field: str, value: object) -> None:
    with pytest.raises(ValueError, match="must be boolean"):
        CueMetadataSettings(**{field: value})  # type: ignore[arg-type]


def test_plan_requires_typed_cue_metadata(tmp_path: Path) -> None:
    drive = image_drive()
    plan = plan_for(drive, [1, 2], tmp_path)
    with pytest.raises(ValueError, match="typed CUE metadata"):
        replace(plan, cue_metadata={"include_text": True})  # type: ignore[arg-type]
