"""EAC's naming scheme rules: checked on OK, replacements and subfolders."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QLineEdit, QMessageBox
from pytestqt.qtbot import QtBot

from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.core.planning.naming import (
    check_scheme,
    log_name,
    render,
    split_scheme,
)
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.naming import check_naming, naming_settings
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings import SettingsDialog


@pytest.mark.parametrize(
    "scheme",
    [
        "%tracknr2% - %title%",
        "%title%",
        "%albumartist%\\%albumtitle%\\%tracknr2% - %title%",
        "%year% - %albumtitle%/%tracknr3% %artist% - %title%",
    ],
)
def test_schemes_eac_accepts(scheme: str) -> None:
    check_scheme(scheme)


@pytest.mark.parametrize(
    ("scheme", "problem"),
    [
        ("", "empty"),
        ("%artist% - %albumtitle%", "track title or a track number"),
        ("C:\\Music\\%title%", "absolute"),
        ("\\%title%", "absolute"),
        ("%tracknr2% - %title%?", "Illegal characters"),
        ("%tracknr2% - %name%", "Unknown naming field: %name%"),
        ("%tracknr2 - %title%", "closing %"),
        ("%albumartist%\\\\%title%", "need a name"),
        ("%albumartist%\\..\\%title%", "need a name"),
        ("%artist%\\%tracknr2% - %title%", "album fields only, not %artist%"),
    ],
)
def test_schemes_eac_refuses(scheme: str, problem: str) -> None:
    with pytest.raises(ValueError, match=problem.replace("?", r"\?")):
        check_scheme(scheme)


def test_backslash_in_the_scheme_makes_folders() -> None:
    assert split_scheme("%albumartist%\\%albumtitle%\\%tracknr2% - %title%") == (
        "%albumartist%/%albumtitle%",
        "%tracknr2% - %title%",
    )
    settings = Preferences()
    settings.update(
        {
            "naming/folder": "Rips",
            "naming/scheme": "%albumartist%\\%tracknr2% - %title%",
        }
    )
    naming = naming_settings(settings)
    assert naming.folder == "Rips/%albumartist%"
    assert naming.track == "%tracknr2% - %title%"


def test_eac_replacements_apply_to_names_and_can_be_changed() -> None:
    values = {"artist": "AC/DC", "title": 'What "Is" It?', "tracknr2": "01"}
    template = "%tracknr2% - %artist% - %title%"
    assert render(template, values, NamingSettings()) == "01 - AC,DC - What ''Is'' It"
    assert log_name("AC/DC", "Live: 1992") == "AC,DC - Live- 1992"

    settings = Preferences()
    settings.update(
        {
            "naming/replace/slash": "+",
            "naming/replace/custom1_character": "&",
            "naming/replace/custom1_text": "and",
        }
    )
    naming = naming_settings(settings)
    values["artist"] = "AC/DC & Friends"
    assert render(template, values, naming) == "01 - AC+DC and Friends - What ''Is'' It"
    assert (
        log_name("AC/DC & Co", "Live", replacements=naming.replacements)
        == "AC+DC and Co - Live"
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"naming/replace/colon": "/"},
        {"naming/replace/custom2_character": "*", "naming/replace/custom2_text": "x"},
    ],
)
def test_replacements_cannot_use_forbidden_characters(
    changes: dict[str, str],
) -> None:
    settings = Preferences()
    settings.update(changes)
    with pytest.raises(ValueError, match="Invalid replacement character"):
        check_naming(settings.snapshot)


def test_ok_refuses_an_invalid_scheme_and_keeps_the_options_open(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    preferences = Preferences(tmp_path / "current.cfg")
    dialog = SettingsDialog("eac", settings=preferences)
    qtbot.addWidget(dialog)
    warnings: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda _parent, _title, text: warnings.append(text),
    )
    scheme = dialog.pages["Filename"].controls["scheme"]
    assert isinstance(scheme, QLineEdit)

    scheme.setText("%artist% - %albumtitle%")
    dialog.show()
    dialog.accept()
    assert dialog.isVisible()
    assert warnings and "track title or a track number" in warnings[0]
    assert preferences.get("naming/scheme") == "%tracknr2% %title%"

    scheme.setText("%albumartist%\\%albumtitle%\\%tracknr2% - %title%")
    example = dialog.pages["Filename"].findChild(QLineEdit, "filename_example")
    assert example is not None
    assert Path(example.text()).parts == ("ABBA", "Number Ones", "03 - Dancing Queen")
    replacement = dialog.pages["Character Replacements"].controls["slash"]
    assert isinstance(replacement, QLineEdit) and replacement.text() == ","
    replacement.setText(" & ")
    dialog.accept()
    assert not dialog.isVisible()
    assert preferences.get("naming/scheme") == (
        "%albumartist%\\%albumtitle%\\%tracknr2% - %title%"
    )
    assert preferences.get("naming/replace/slash") == " & "


def test_extraction_writes_into_the_schemes_folders(
    qtbot: QtBot, tmp_path: Path
) -> None:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update(
        {
            "drive/offset/accuraterip": False,
            "naming/scheme": "%albumartist%\\%albumtitle%\\%tracknr2% - %title%",
        }
    )
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite3")
    qtbot.addWidget(window)
    controller = window.controller
    controller.load_virtual("quick")
    insertion = controller.insertion
    insertion.dismiss()
    qtbot.waitUntil(lambda: not insertion.runner.busy)
    window.model.check_all(False)
    window.model.check_rows([0], True)

    rip = tmp_path / "rip"
    rip.mkdir()
    dialog = controller.start_extraction(rip)
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=30000)
    result = dialog.job_result
    assert result is not None and result.phase == JobPhase.COMPLETED

    disc = controller.disc
    album = rip / disc.artist / disc.title
    first = disc.tracks[0]
    assert (album / f"{first.number:02d} - {first.title}.wav").is_file()
    # The log goes into the album's folder, beside the tracks.
    assert result.log_path is not None and result.log_path.parent == album


def test_eac_s_default_scheme_and_a_literal_percent_sign() -> None:
    assert NamingSettings().track == "%tracknr2% %title%"
    values = {"tracknr2": "03", "title": "Northern Lights"}

    check_scheme("%tracknr2% %% %title%")
    assert render("%tracknr2% %title%", values, NamingSettings()) == (
        "03 Northern Lights"
    )
    assert render("%tracknr2% 100%% %title%", values, NamingSettings()) == (
        "03 100% Northern Lights"
    )
    with pytest.raises(ValueError, match="closing %"):
        check_scheme("%tracknr2% 100% %title")
