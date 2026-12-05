"""The CD Layout Editor's menus, erasing, CD-R information and capacity test."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QMenu, QMessageBox
from pytestqt.qtbot import QtBot
from support.writing import wave_file, writer

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.devices import (
    CAPACITY_TEST_SECTORS,
    CapacityTest,
    DiscStatus,
    MediaDetails,
    Recorder,
    WritableMedia,
    WriteCapabilities,
)
from openaudiocopy.demo.writing import NOMINAL_SECTORS, OVERBURN_SECTORS
from openaudiocopy.devices.writing import native
from openaudiocopy.ui.writing.disc_information import (
    CapacityDialog,
    CdrInformationDialog,
    capacity_note,
)


def menu_texts(window: object) -> dict[str, list[str]]:
    from openaudiocopy.ui.writing.window import WritingWindow

    assert isinstance(window, WritingWindow)
    layout = window.layout()
    assert layout is not None
    bar = layout.menuBar()
    assert bar is not None
    menus = {}
    for action in bar.actions():
        menu = action.menu()
        assert isinstance(menu, QMenu)
        menus[action.text()] = [
            "---" if item.isSeparator() else item.text() for item in menu.actions()
        ]
    return menus


def test_menus_follow_eac_and_keep_oac_commands(qtbot: QtBot, tmp_path: Path) -> None:
    window, _ = writer(qtbot, tmp_path)

    assert menu_texts(window) == {
        "&File": [
            "&New CUE Sheet",
            "---",
            "&Load CUE Sheet / Project...",
            "&Save CUE Sheet...",
            "Save &Project...",
            "---",
            "&Edit CUE Sheet...",
            "---",
            "E&xit",
        ],
        "&Layout": [
            "Append Files As New Track (Index &1)...",
            "Append Files As New Track (Index &0 && 1)...",
            "Append Files As New &Index...",
            "---",
            "&Edit Selected Indices...",
            "Track &Properties...",
            "Delete Selected I&ndices",
            "Move Track &Up",
            "Move Track &Down",
            "---",
            "Edit &CD Information...",
            "---",
            "&Add 2 Second Gap On Append",
        ],
        "&CD-R": [
            "&Write CD...",
            "---",
            "&Display CD-R Information...",
            "&Test CD-R Capacity...",
            "&Import EAC CD-R Types...",
            "---",
            "&Quick Erase CD-RW...",
            "&Full Erase CD-RW...",
        ],
    }
    assert window.menu_actions["new"].shortcut().toString() == "Ctrl+N"
    assert window.menu_actions["close"].shortcut().toString() == "Ctrl+W"

    window.menu_actions["close"].trigger()
    assert not window.isVisible()


@pytest.mark.parametrize("quick", [True, False])
def test_quick_and_full_erase_reach_the_recorder(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    questions: list[str],
    quick: bool,
) -> None:
    window, backend = writer(qtbot, tmp_path)
    erased: list[bool] = []
    erase = backend.erase

    def record(*args: object, quick: bool) -> None:
        erased.append(quick)
        erase(*args, quick=quick)  # type: ignore[arg-type]

    monkeypatch.setattr(backend, "erase", record)
    action = "quick_erase" if quick else "erase"
    assert window.menu_actions[action].isEnabled()
    window.menu_actions[action].trigger()
    qtbot.waitUntil(lambda: not window.busy)

    assert erased == [quick]
    assert questions == [
        "Erasing this CD-RW will delete all data on it!\n\n"
        "Do you really want to continue?"
    ]
    # EAC's small CD Write window, then its result message.
    assert window.write_progress.windowTitle() == "Erasing CD-RW"
    assert window.write_progress.compact
    prompt = window.write_progress.result_prompt
    assert prompt.isVisible() and prompt.text() == "Erasing successfully finished!"
    prompt.accept()


def test_native_erase_and_capacity_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[dict[str, object]] = []
    answers: list[object] = [
        {"complete": True},
        {"reached": 367000, "complete": False},
    ]

    def helper(
        request: dict[str, object], *_args: object, **_options: object
    ) -> object:
        requests.append(request)
        return answers.pop(0)

    monkeypatch.setattr(native, "run_helper", helper)
    media = WritableMedia(
        recorder=Recorder("device", "Recorder"),
        generation="1",
        kind="CD-RW",
        blank=True,
        erasable=True,
        capacity=359849,
        speeds=(),
        capabilities=WriteCapabilities(True, True, True, True, False, True, True),
    )
    token = CancellationToken()

    native.NativeWriter().erase(media, token, lambda _: None, quick=True)
    test = native.NativeWriter().test_capacity(
        media, CAPACITY_TEST_SECTORS, 0, token, lambda _: None
    )
    assert requests[0]["quick"] is True
    assert requests[1]["command"] == "capacity"
    assert requests[1]["sectors"] == CAPACITY_TEST_SECTORS
    assert test == CapacityTest(
        nominal=359849, tested=CAPACITY_TEST_SECTORS, reached=367000, completed=False
    )
    # The stated overburn keeps one minute in hand, as EAC does.
    assert test.overburn == 367000 - 4500

    unsupported = replace(
        media,
        capabilities=WriteCapabilities(True, True, True, True, False, True, False),
    )
    with pytest.raises(ValueError, match="cannot test"):
        native.NativeWriter().test_capacity(
            unsupported, CAPACITY_TEST_SECTORS, 0, token, lambda _: None
        )


def test_native_disc_details_are_read_strictly() -> None:
    details = native._details(
        {
            "status": "open",
            "used": 120000,
            "disc_type": "CD-DA or CD-ROM",
            "atip_lead_in": "97:24:01",
        }
    )
    assert details == MediaDetails(
        status=DiscStatus.OPEN_SESSION,
        used=120000,
        disc_type="CD-DA or CD-ROM",
        atip_lead_in="97:24:01",
        manufacturer="Taiyo Yuden Company Limited",
    )
    unknown = {
        "status": None,
        "used": None,
        "disc_type": None,
        "atip_lead_in": None,
    }
    assert native._details(unknown) == MediaDetails()
    with pytest.raises(ValueError):
        native._details({**unknown, "status": "closed"})
    with pytest.raises(ValueError):
        native._details({**unknown, "used": -1})


def test_cd_r_information_follows_the_virtual_disc(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, backend = writer(qtbot, tmp_path)
    window.menu_actions["media"].trigger()
    dialog = window.findChild(CdrInformationDialog)
    assert dialog is not None and dialog.isVisible()
    assert dialog.values["CD status :"] == "Empty"
    assert dialog.values["Content type :"] == "Empty"
    assert dialog.values["Used space :"].startswith("00:00.00")
    assert dialog.values["Free space :"].startswith("80:00.00")
    assert dialog.values["Capacity :"] == dialog.values["Free space :"]
    assert dialog.values["CD manufacturer :"] == "OpenAudioCopy virtual disc"
    assert dialog.values["ATIP lead-in :"] == "97:00:00"
    assert dialog.values["Media identifier :"] == ""
    dialog.reject()

    # After writing, the disc is finished and its space is used.
    path = tmp_path / "track.wav"
    wave_file(path, 8 * 44100)
    window.set_project(open_files((path,), CancellationToken()))
    window.write_layout.click()
    window.write.click()
    qtbot.waitUntil(lambda: not window.busy, timeout=15000)
    window.write_progress.result_prompt.accept()
    window._media(backend.media)
    assert not backend.media.blank
    dialog = CdrInformationDialog(backend.media, window)
    assert dialog.values["CD status :"] == "Finished"
    assert dialog.values["Content type :"] == "CD-DA or CD-ROM"
    assert dialog.values["Free space :"].startswith("00:00.00")
    assert dialog.values["Used space :"].startswith("00:08.00")
    assert not window.menu_actions["capacity"].isEnabled()


def test_capacity_test_measures_overburn_without_recording(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, backend = writer(qtbot, tmp_path)
    assert window.menu_actions["capacity"].isEnabled()

    window.menu_actions["capacity"].trigger()
    assert window.write_progress.windowTitle() == "Determine CD-R Capacity"
    qtbot.waitUntil(lambda: not window.busy)

    dialog = window.findChild(CapacityDialog)
    assert dialog is not None and dialog.isVisible()
    overburn = NOMINAL_SECTORS + OVERBURN_SECTORS - 4500
    assert dialog.rows["Nominal capacity :"] == ("80:00.00", "360,000", "703.1")
    assert dialog.rows["Overburn capacity :"] == (
        "80:40.00",
        f"{overburn:,}",
        "709.0",
    )
    assert "81:40.00" in dialog.note.text()
    assert "01:00.00 in hand" in dialog.note.text()
    assert not window.write_progress.result_prompt.isVisible()

    # A simulation records nothing.
    assert backend.media.blank and not backend.path.exists()


def test_capacity_notes_say_what_the_test_showed() -> None:
    complete = CapacityTest(
        nominal=359849,
        tested=CAPACITY_TEST_SECTORS,
        reached=CAPACITY_TEST_SECTORS,
        completed=True,
    )
    assert complete.overburn == CAPACITY_TEST_SECTORS - 4500
    assert complete.can_save
    assert "accepted the whole 95:00.00 test" in capacity_note(complete)

    refused = CapacityTest(
        nominal=359849, tested=CAPACITY_TEST_SECTORS, reached=0, completed=False
    )
    assert refused.overburn is None and not refused.can_save
    assert "could not be measured" in capacity_note(refused)


def test_add_two_second_gap_is_remembered(qtbot: QtBot, tmp_path: Path) -> None:
    from support.playback_ui import close, window_for

    from openaudiocopy.ui.writing.window import WritingWindow

    main, _ = window_for(qtbot, tmp_path)
    try:
        main.controller.execute("write_disc")
        window = main.document_windows[-1]
        assert isinstance(window, WritingWindow)
        assert not window.menu_actions["append_gap"].isChecked()
        window.menu_actions["append_gap"].trigger()
        assert main.controller.settings.get("write/append_gap") is True
        window.close()
        qtbot.waitUntil(lambda: window not in main.document_windows)

        main.controller.execute("write_disc")
        reopened = main.document_windows[-1]
        assert isinstance(reopened, WritingWindow) and reopened is not window
        assert reopened.menu_actions["append_gap"].isChecked()
    finally:
        close(qtbot, main)


def test_questions_fixture_is_used(questions: list[str]) -> None:
    # The writing conftest answers QMessageBox.question with Yes.
    assert QMessageBox.question(None, "", "Ask?") == QMessageBox.StandardButton.Yes
    assert questions == ["Ask?"]
