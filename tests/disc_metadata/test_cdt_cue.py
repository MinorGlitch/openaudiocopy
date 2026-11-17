"""External CD-Text reaches CUE writing and splitting without changing audio."""

import wave
from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog, QInputDialog
from pytestqt.qtbot import QtBot
from test_selected_extraction_ui import make_window
from writing.test_import_ui import writer
from writing.test_preparation import wave_file

from openaudiocopy.application.cue_text import (
    CdTextSelectionRequired,
    read_cue_text,
)
from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.model import SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.application.writing.project import open_cue
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.cue.parser import parse_cue
from openaudiocopy.core.disc_metadata.cdt import encode_cdt
from openaudiocopy.core.disc_metadata.cdtext import DiscTextBlock, TextField
from openaudiocopy.ui.workflows.split_audio import SplitAudioDialog

FROZEN_CDT = bytes.fromhex(
    "80000000416c62756d004f6e65005477f670"
    "800201026f0000000000000000000000ebf3"
    "8f000200000102000200000000000000f133"
    "8f01030000000000000000030400000089e8"
    "8f02040000000000090000000000000067e1"
)


def image(root: Path, *, multilingual: bool = False) -> tuple[Path, bytes]:
    pcm = wave_file(root / "audio.wav", 600 * 588)
    cue = root / "audio.cue"
    cue.write_text(
        'CDTEXTFILE "text.cdt"\nFILE "audio.wav" WAVE\n'
        "TRACK 01 AUDIO\nINDEX 01 00:00:00\n"
        "TRACK 02 AUDIO\nINDEX 01 00:04:00\n",
    )
    text = FROZEN_CDT
    if multilingual:
        text = encode_cdt(
            (
                DiscTextBlock(0, 9, (TextField(0, "TITLE", "English album"),)),
                DiscTextBlock(
                    1,
                    15,
                    (
                        TextField(0, "TITLE", "Album français"),
                        TextField(1, "TITLE", "Un"),
                        TextField(2, "TITLE", "Deux"),
                    ),
                ),
            ),
            (1, 2),
        )
    (root / "text.cdt").write_bytes(text)
    return cue, pcm


def test_frozen_cdt_reaches_authoring_and_split_outputs(tmp_path: Path) -> None:
    cue, pcm = image(tmp_path)
    token = CancellationToken()
    opened = open_cue(cue, token)
    assert opened.project.title == "Album"
    assert [track.title for track in opened.project.tracks] == ["One", "Two"]

    plan = prepare_split(cue, tmp_path, SplitOptions(mode=SplitMode.CORRECTED), token)
    result = run_split(plan, token)
    assert result.status == "Completed", result.error
    actual = bytearray()
    for output in result.outputs:
        with wave.open(str(output.path), "rb") as stream:
            actual.extend(stream.readframes(stream.getnframes()))
    assert actual == pcm
    sheets = tuple(plan.directory.glob("*.cue"))
    assert len(sheets) == 1
    parsed = parse_cue(sheets[0].read_bytes())
    assert parsed.album.title == "Album"
    assert [track.title for track in parsed.tracks] == ["One", "Two"]
    assert parsed.cdtext_file is None


def test_cue_fields_override_cdt_without_collapsing_lists(tmp_path: Path) -> None:
    cue, _ = image(tmp_path)
    text = cue.read_text().replace(
        "TRACK 01 AUDIO\n",
        'TRACK 01 AUDIO\nTITLE ""\nREM COMPOSER "A"\nREM COMPOSER "B"\n',
    )
    cue.write_text(text)
    _, document = read_cue_text(cue, CancellationToken())
    assert document.tracks[0].title == ""
    assert [(k, v) for k, v in document.tracks[0].tags if k == "COMPOSER"] == [
        ("COMPOSER", "A"),
        ("COMPOSER", "B"),
    ]
    assert document.tracks[1].title == "Two"


def test_multilingual_cue_requires_a_choice(tmp_path: Path) -> None:
    cue, _ = image(tmp_path, multilingual=True)
    token = CancellationToken()
    with pytest.raises(CdTextSelectionRequired):
        open_cue(cue, token)
    opened = open_cue(cue, token, cdtext_block=1)
    assert opened.project.title == "Album français"
    assert [track.title for track in opened.project.tracks] == ["Un", "Deux"]


def test_missing_or_damaged_sidecar_stops_before_outputs(tmp_path: Path) -> None:
    cue, _ = image(tmp_path)
    sidecar = tmp_path / "text.cdt"
    sidecar.write_bytes(FROZEN_CDT[:-1])
    with pytest.raises(ValueError):
        prepare_split(
            cue,
            tmp_path,
            SplitOptions(mode=SplitMode.CORRECTED),
            CancellationToken(),
        )
    sidecar.unlink()
    with pytest.raises(FileNotFoundError):
        open_cue(cue, CancellationToken())
    assert tuple(tmp_path.glob("*-split-*")) == ()


def test_writer_offers_actual_languages(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cue, _ = image(tmp_path, multilingual=True)
    window, _ = writer(qtbot, tmp_path)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(cue), ""))
    offered: list[str] = []

    def choose(*args: object, **_kwargs: object) -> tuple[str, bool]:
        choices = args[3]
        assert isinstance(choices, tuple)
        offered.extend(choices)
        return choices[1], True

    monkeypatch.setattr(QInputDialog, "getItem", choose)
    window.open_button.click()
    qtbot.waitUntil(lambda: not window.busy and window.opened is not None)
    assert offered == ["English · 1", "French · 2"]
    assert window.title.text() == "Album français"


def test_split_language_choice_rebuilds_review(qtbot: QtBot, tmp_path: Path) -> None:
    cue, _ = image(tmp_path, multilingual=True)
    window = make_window(qtbot, tmp_path)
    dialog = SplitAudioDialog(
        cue,
        tmp_path,
        SplitMode.CORRECTED,
        window.controller.settings,
        window.controller.workspaces.current.encoders,
        window,
    )
    window.show_dialog(dialog)
    qtbot.waitUntil(lambda: not dialog.busy and dialog.cdtext_language.count() == 3)
    assert dialog.plan is None and not dialog.start_button.isEnabled()
    dialog.cdtext_language.setCurrentIndex(2)
    qtbot.waitUntil(lambda: not dialog.busy and dialog.plan is not None)
    assert dialog.plan is not None
    assert dialog.plan.document.album.title == "Album français"
    assert dialog.start_button.isEnabled()
    dialog.reject()


@pytest.mark.parametrize(
    "declarations",
    ['CDTEXTFILE ""', 'CDTEXTFILE "a.cdt"\nCDTEXTFILE "b.cdt"'],
)
def test_invalid_cdt_declarations_are_rejected(declarations: str) -> None:
    cue = declarations + '\nFILE "a.wav" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00'
    with pytest.raises(ValueError, match="CDTEXTFILE"):
        parse_cue(cue.encode())
