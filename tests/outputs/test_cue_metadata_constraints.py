"""Generated CUE text observes the same bounds and syntax as imported sheets."""

from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.parser import parse_cue
from openaudiocopy.core.models.output import AlbumMetadata, CueIndex, CueSheet, CueTrack
from openaudiocopy.core.models.units import SampleFramePosition
from openaudiocopy.outputs.cue import render_cue, write_cue


def sheet(tags: tuple[tuple[str, str], ...]) -> CueSheet:
    return CueSheet(
        filename="album.cue",
        session_number=1,
        album=AlbumMetadata(),
        tracks=(
            CueTrack(
                number=1,
                title="",
                performer="",
                indices=(CueIndex(1, "track.wav", SampleFramePosition(0)),),
            ),
        ),
        tags=tags,
    )


def test_longest_supported_comment_roundtrips_without_truncation() -> None:
    comment = "é" * (8192 - len('REM COMMENT ""'))
    text = render_cue(sheet((("COMMENT", comment), ("COMMENT", "Second value"))))
    imported = parse_cue(text.encode())
    assert imported.tags == (("COMMENT", comment), ("COMMENT", "Second value"))


@pytest.mark.parametrize("scope", ["album", "track"])
def test_text_limit_failure_does_not_create_a_cue_file(
    tmp_path: Path, scope: str
) -> None:
    planned = sheet(())
    if scope == "album":
        planned = replace(planned, album=AlbumMetadata(title="A" * 8192))
    else:
        planned = replace(
            planned, tracks=(replace(planned.tracks[0], title="A" * 8192),)
        )
    path = tmp_path / "album.cue"
    with pytest.raises(ValueError, match="exceeds 8192 characters"):
        write_cue(planned, path, CancellationToken())
    assert not path.exists()


def test_repeated_valid_sized_fields_cannot_exceed_sheet_size() -> None:
    planned = sheet((("COMMENT", "x" * 8000),) * 600)
    with pytest.raises(ValueError, match="4194304 bytes"):
        render_cue(planned)


def test_out_of_scope_identifiers_remain_metadata() -> None:
    planned = sheet((("ISRC", "GBABC2600001"),))
    planned = replace(
        planned,
        tracks=(replace(planned.tracks[0], tags=(("BARCODE", "0123456789012"),)),),
    )
    imported = parse_cue(render_cue(planned).encode())
    assert imported.tags == (("ISRC", "GBABC2600001"),)
    assert imported.tracks[0].tags == (("BARCODE", "0123456789012"),)
