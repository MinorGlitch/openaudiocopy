"""Independent checks at the CD-Text file's writing and splitting boundaries."""

from pathlib import Path

from openaudiocopy.application.cue_text import read_cue_text
from openaudiocopy.application.splitting.model import SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.application.writing.project import open_cue
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode

from .test_cdt_cue import image
from .test_cdtext import _block


def test_writer_retains_notice_about_omitted_sidecar_field(tmp_path: Path) -> None:
    cue, _ = image(tmp_path)
    (tmp_path / "text.cdt").write_bytes(
        _block(
            (
                (0x80, 0, 0, b"Album\0One\0"),
                (0x8A, 0, 0, b"Private\0"),
            ),
        ),
    )
    token = CancellationToken()
    _, document = read_cue_text(cue, token)
    assert any("unsupported private field" in w for w in document.warnings)

    opened = open_cue(cue, token)
    assert any("unsupported private field" in w for w in opened.notices)


def test_explicit_empty_artist_stays_empty_in_writer(tmp_path: Path) -> None:
    cue, _ = image(tmp_path)
    cue.write_text(
        cue.read_text().replace("TRACK 01 AUDIO\n", 'TRACK 01 AUDIO\nPERFORMER ""\n'),
    )
    (tmp_path / "text.cdt").write_bytes(
        _block(((0x81, 0, 0, b"Band\0One\0Two"), (0x81, 2, 3, b"\0"))),
    )
    token = CancellationToken()
    _, document = read_cue_text(cue, token)
    assert document.tracks[0].performer == ""
    assert ("ARTIST", "") in document.tracks[0].tags

    opened = open_cue(cue, token)
    assert opened.project.tracks[0].performer == ""
    assert opened.project.tracks[1].performer == "Two"


def test_split_sidecar_fields_reach_output_metadata(tmp_path: Path) -> None:
    cue, _ = image(tmp_path)
    (tmp_path / "text.cdt").write_bytes(
        _block(
            (
                (0x82, 1, 0, b"Lyricist\0"),
                (0x84, 1, 0, b"Arranger\0"),
            ),
        ),
    )
    plan = prepare_split(
        cue,
        tmp_path,
        SplitOptions(mode=SplitMode.CORRECTED),
        CancellationToken(),
    )
    assert ("LYRICIST", "Lyricist") in plan.document.tracks[0].tags
    assert ("ARRANGER", "Arranger") in plan.document.tracks[0].tags
    assert any("lyricist" in w and "arranger" in w for w in plan.warnings)
