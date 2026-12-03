"""Saved CD-R types: manufacturers, matching, the store and EAC's file."""

import struct
from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog, QMessageBox
from pytestqt.qtbot import QtBot
from support.writing import writer

from openaudiocopy.core.writing.disc_types import (
    DiscType,
    find_disc_type,
    merge_disc_types,
    save_disc_type,
)
from openaudiocopy.core.writing.manufacturers import cd_manufacturer
from openaudiocopy.devices.writing.disc_types import (
    DiscTypeStore,
    read_eac_disc_types,
)
from openaudiocopy.ui.writing.disc_information import CapacityDialog

VIRTUAL_DISC = "OpenAudioCopy virtual disc"


def eac_record(name: str, manufacturer: str, nominal: int, overburn: int) -> bytes:
    return struct.pack(
        "<128s128siii",
        name.encode("utf-16-le"),
        manufacturer.encode("utf-16-le"),
        nominal,
        overburn,
        7,
    )


def test_manufacturers_are_named_from_the_atip_lead_in() -> None:
    assert cd_manufacturer("97:24:01") == "Taiyo Yuden Company Limited"
    # A frame ending in zero also covers the nine frames after it.
    assert cd_manufacturer("97:26:66") == "CMC Magnetics Corporation"
    assert cd_manufacturer("97:15:17") == "Ritek Corp"
    assert cd_manufacturer("97:00:00") == ""
    assert cd_manufacturer("") == ""
    assert cd_manufacturer("97:24") == ""


def test_saved_types_match_by_lead_in_or_imported_manufacturer() -> None:
    measured = DiscType(
        "Verbatim 80", "CMC Magnetics Corporation", 359849, 364000, "97:26:66"
    )
    imported = DiscType("Old EAC name", "Taiyo Yuden Company Limited", 359849, 362000)
    other = DiscType(
        "Short disc", "CMC Magnetics Corporation", 333000, 336000, "97:26:66"
    )
    types = (measured, imported, other)

    assert (
        find_disc_type(types, 359849, "97:26:66", "CMC Magnetics Corporation")
        == measured
    )
    assert find_disc_type(types, 333000, "97:26:66", "") == other
    assert (
        find_disc_type(types, 359849, "97:24:01", "taiyo yuden company limited")
        == imported
    )
    assert find_disc_type(types, 359849, "97:27:00", "Ricoh Company Limited") is None

    renamed = DiscType(
        "Verbatim Datalife", "CMC Magnetics Corporation", 359849, 365000, "97:26:66"
    )
    assert save_disc_type(types, renamed) == (renamed, imported, other)
    fresh = DiscType("New", "Ricoh Company Limited", 359849, 361000, "97:27:00")
    assert save_disc_type(types, fresh) == (*types, fresh)
    assert merge_disc_types(types, (measured, fresh)) == (*types, fresh)

    with pytest.raises(ValueError):
        DiscType("", "x", 1, 1)
    with pytest.raises(ValueError):
        DiscType("A" * 33, "x", 1, 1)
    with pytest.raises(ValueError):
        DiscType("Name", "x", 1, 1, "97-24-01")


def test_store_saves_and_sets_aside_an_unreadable_file(tmp_path: Path) -> None:
    store = DiscTypeStore(tmp_path / "cdr-types.json")
    assert store.load() == ()
    saved = (
        DiscType(
            "Verbatim 80", "CMC Magnetics Corporation", 359849, 364000, "97:26:66"
        ),
    )
    store.save(saved)
    assert store.load() == saved

    store.path.write_text("{not json")
    with pytest.raises(ValueError):
        store.load()
    aside = store.set_aside()
    assert aside.name == "cdr-types.unreadable.json" and aside.exists()
    assert store.load() == ()


def test_eac_cd_r_types_are_read_and_bad_records_skipped() -> None:
    data = (
        eac_record("Verbatim 80", "CMC Magnetics", 359849, 362000)
        + eac_record("", "Nobody", 359849, 362000)
        + eac_record("TDK", "TDK Corporation", -1, 360000)
    )
    imported = read_eac_disc_types(data)
    assert imported.types == (DiscType("Verbatim 80", "CMC Magnetics", 359849, 362000),)
    assert imported.skipped == 2

    with pytest.raises(ValueError, match="CDRTYPES"):
        read_eac_disc_types(data[:-1])


def test_a_capacity_result_is_saved_and_shown_next_time(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = writer(qtbot, tmp_path)
    store = DiscTypeStore(tmp_path / "cdr-types.json")
    window.disc_types = store

    window.menu_actions["capacity"].trigger()
    qtbot.waitUntil(lambda: not window.busy)
    dialog = window.findChild(CapacityDialog)
    assert dialog is not None and dialog.saved is None
    assert dialog.save is not None and not dialog.save.isEnabled()
    dialog.identifier.setCurrentText("Virtual 80")
    assert dialog.save.isEnabled()
    dialog.save.click()

    (saved,) = store.load()
    assert saved.name == "Virtual 80"
    assert saved.manufacturer == VIRTUAL_DISC
    assert saved.atip_lead_in == "97:00:00"
    assert "Virtual 80" in window.status.text()

    # The next test of the same kind of disc shows the saved name and capacity.
    window.menu_actions["capacity"].trigger()
    qtbot.waitUntil(lambda: not window.busy)
    second = [
        item
        for item in window.findChildren(CapacityDialog)
        if item is not dialog and item.isVisible()
    ]
    assert len(second) == 1
    assert second[0].saved == saved
    assert second[0].identifier.currentText() == "Virtual 80"
    assert "Saved overburn capacity :" in second[0].rows
    second[0].reject()
    assert store.load() == (saved,)

    window.menu_actions["media"].trigger()
    from openaudiocopy.ui.writing.disc_information import CdrInformationDialog

    information = window.findChild(CdrInformationDialog)
    assert information is not None
    assert information.values["Media identifier :"] == "Virtual 80"


def test_eac_types_are_imported_from_the_cd_r_menu(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = writer(qtbot, tmp_path)
    assert not window.menu_actions["import_disc_types"].isEnabled()
    store = DiscTypeStore(tmp_path / "cdr-types.json")
    window.disc_types = store
    window._controls()
    assert window.menu_actions["import_disc_types"].isEnabled()

    eac_file = tmp_path / "CDRTYPES.DAT"
    eac_file.write_bytes(
        eac_record("Verbatim 80", "CMC Magnetics", 359849, 362000)
        + eac_record("", "Nobody", 359849, 362000)
    )
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *_args: (str(eac_file), "")
    )
    shown: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "information", lambda _parent, _title, text: shown.append(text)
    )
    window.menu_actions["import_disc_types"].trigger()

    assert store.load() == (DiscType("Verbatim 80", "CMC Magnetics", 359849, 362000),)
    assert shown == ["Imported 1 CD-R types from EAC. 1 could not be used."]
    assert eac_file.stat().st_size == 2 * 268


def test_the_virtual_workspace_keeps_its_own_cd_r_types(
    qtbot: QtBot, tmp_path: Path
) -> None:
    from support.playback_ui import close, window_for

    from openaudiocopy.ui.writing.window import WritingWindow

    main, _ = window_for(qtbot, tmp_path)
    try:
        workspace = main.controller.virtual_workspace
        assert workspace is not None
        main.controller.execute("write_disc")
        window = main.document_windows[-1]
        assert isinstance(window, WritingWindow) and window.disc_types is not None
        assert window.disc_types.path.parent == workspace.offsets.directory.parent
        assert main.controller.settings.path is not None
        assert window.disc_types.path.parent != main.controller.settings.path.parent
    finally:
        close(qtbot, main)
