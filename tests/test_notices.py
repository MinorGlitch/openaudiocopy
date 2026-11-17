"""License selection follows installed dependencies and works without a browser."""

from importlib.metadata import PackageNotFoundError, PathDistribution
from pathlib import Path

import pytest
from packaging.utils import canonicalize_name
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialogButtonBox, QPushButton
from pytestqt.qtbot import QtBot

from openaudiocopy import notices
from openaudiocopy.ui.workflows.about import AboutDialog
from openaudiocopy.ui.workflows.licenses import LicensesDialog


def _package(
    root: Path,
    name: str,
    *,
    requires: tuple[str, ...] = (),
    license_text: str | None = "Example license",
    license_expression: str = "MIT",
) -> PathDistribution:
    path = root / f"{name}-1.0.dist-info"
    path.mkdir()
    headers = [
        "Metadata-Version: 2.4",
        f"Name: {name}",
        "Version: 1.0",
        f"License-Expression: {license_expression}",
        *(f"Requires-Dist: {item}" for item in requires),
    ]
    (path / "METADATA").write_text("\n".join(headers) + "\n", encoding="utf-8")
    record = []
    if license_text is not None:
        (path / "licenses").mkdir()
        (path / "licenses" / "LICENSE").write_text(license_text, encoding="utf-8")
        record.append(f"{path.name}/licenses/LICENSE,,")
    (path / "RECORD").write_text("\n".join(record), encoding="utf-8")
    return PathDistribution(path)


def _install(monkeypatch: pytest.MonkeyPatch, *packages: PathDistribution) -> None:
    installed = {
        canonicalize_name(package.metadata["Name"]): package for package in packages
    }

    def lookup(name: str) -> PathDistribution:
        try:
            return installed[canonicalize_name(name)]
        except KeyError:
            raise PackageNotFoundError(name) from None

    monkeypatch.setattr(notices, "distribution", lookup)


def test_only_active_dependencies_and_requested_extras_are_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(
        monkeypatch,
        _package(
            tmp_path,
            "openaudiocopy",
            requires=("reader[images]", 'unused; sys_platform == "never"'),
        ),
        _package(
            tmp_path,
            "reader",
            requires=('pictures; extra == "images"', 'devtool; extra == "tests"'),
        ),
        _package(tmp_path, "pictures", requires=("reader",)),
        _package(tmp_path, "devtool"),
        _package(tmp_path, "unused"),
    )

    titles = [notice.title for notice in notices.third_party_notices()]

    assert sum(title.startswith("reader ") for title in titles) == 1
    assert sum(title.startswith("pictures ") for title in titles) == 1
    assert not any(title.startswith(("devtool", "unused")) for title in titles)


def test_missing_component_or_file_keeps_other_notices_readable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = _package(tmp_path, "reader")
    (tmp_path / "reader-1.0.dist-info/licenses/LICENSE").unlink()
    _install(
        monkeypatch,
        _package(tmp_path, "openaudiocopy", requires=("reader", "absent", "intact")),
        reader,
        _package(tmp_path, "intact", license_text="Full original notice"),
    )

    result = notices.available_notices(third_party=True)

    assert any(notice.text == "Full original notice" for notice in result)
    assert any(
        notice.title == "absent" and "not installed" in notice.text for notice in result
    )
    assert any(
        notice.title.startswith("reader ")
        and ("missing" in notice.text or "does not include" in notice.text)
        for notice in result
    )


def test_qt_license_texts_are_available_when_wheel_omits_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(
        monkeypatch,
        _package(tmp_path, "openaudiocopy", requires=("PySide6",)),
        _package(
            tmp_path,
            "PySide6",
            license_text=None,
            license_expression="(LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only)",
        ),
    )

    result = [
        item
        for item in notices.third_party_notices()
        if item.title.startswith("PySide6 ")
    ]

    assert len(result) == 3
    assert all("GENERAL PUBLIC LICENSE" in item.text for item in result)
    assert all(len(item.text) > 7000 for item in result)


def test_gpl_copies_match_root_license() -> None:
    root = Path(__file__).resolve().parents[1]
    expected = (root / "LICENSE").read_text(encoding="utf-8")

    assert notices.application_license().text == expected
    assert (root / "native/audio-kernels/LICENSE").read_text(
        encoding="utf-8"
    ) == expected


def test_frozen_python_license_uses_bundled_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    licenses = tmp_path / "licenses"
    python = licenses / "python"
    python.mkdir(parents=True)
    (python / "LICENSE.txt").write_text("Bundled Python license", encoding="utf-8")
    (licenses / "SQLite.txt").write_text("SQLite notice", encoding="utf-8")
    (licenses / "SoX.txt").write_text("SoX notice", encoding="utf-8")
    monkeypatch.setattr(notices, "_dependencies", lambda: [])
    monkeypatch.setattr(notices, "files", lambda package: tmp_path)
    monkeypatch.setattr(notices.sysconfig, "get_path", lambda name: str(tmp_path))

    result = notices.third_party_notices()

    assert notices.LicenseNotice("Python", "Bundled Python license") in result


@pytest.mark.parametrize("third_party", [False, True])
def test_license_dialog_returns_to_about_and_closes_with_parent(
    qtbot: QtBot, third_party: bool
) -> None:
    dialog = AboutDialog()
    qtbot.addWidget(dialog)
    dialog.show()
    button_text = "Third-party Notices" if third_party else "View License"
    button = next(
        button
        for button in dialog.findChildren(QPushButton)
        if button.text() == button_text
    )

    button.click()
    child = dialog.findChild(LicensesDialog)
    assert child is not None and child.isVisible()
    assert child.text.toPlainText()
    if not third_party:
        assert "GNU GENERAL PUBLIC LICENSE" in child.text.toPlainText()
    else:
        child.selector.setCurrentIndex(child.selector.count() - 1)
        assert child.text.toPlainText()

    qtbot.keyClick(child, Qt.Key.Key_Escape)
    assert dialog.isVisible() and not child.isVisible()

    button.click()
    child = dialog._license_dialog
    assert child is not None and child.isVisible()
    buttons = dialog.findChild(QDialogButtonBox)
    assert buttons is not None
    buttons.button(QDialogButtonBox.StandardButton.Ok).click()
    assert not dialog.isVisible() and not child.isVisible()
