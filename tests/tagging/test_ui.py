from collections.abc import Iterator
from pathlib import Path
from shutil import copyfile
from threading import Event, get_ident

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from pytestqt.qtbot import QtBot

from openaudiocopy.application.tagging.model import TagPlan, TagResult
from openaudiocopy.application.tagging.prepare import Progress
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import AudioPicture
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.tagging import window
from openaudiocopy.ui.tagging.artwork import ArtworkDialog
from openaudiocopy.ui.tagging.window import TagFilesDialog
from openaudiocopy.ui.workflows import tag_files
from tagging.helpers import read_prefix_tags


@pytest.fixture
def dialog(qtbot: QtBot, tagged_file: Path, tmp_path: Path) -> Iterator[TagFilesDialog]:
    editor = TagFilesDialog((tagged_file,), Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(editor)
    editor.show()
    qtbot.waitUntil(lambda: bool(editor.files) and not editor.busy)
    yield editor
    editor.reject()
    qtbot.waitUntil(lambda: not editor.busy)


def test_batch_edits_require_review_and_run_off_ui(
    dialog: TagFilesDialog,
    qtbot: QtBot,
    tagged_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ui_thread = get_ident()
    threads = []
    apply = window.apply_changes

    def tracked(
        plan: TagPlan, cancel: CancellationToken, progress: Progress
    ) -> TagResult:
        threads.append(get_ident())
        return apply(plan, cancel, progress)

    monkeypatch.setattr(window, "apply_changes", tracked)
    dialog.field.setCurrentText("ARTIST")
    assert dialog.action.currentIndex() == 0
    dialog.action.setCurrentIndex(1)
    dialog.values.set_values(("New first", "New second"))
    dialog.change_field()
    assert not dialog.apply.isEnabled()
    dialog.prepare()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.plan is not None, dialog.status.text()
    assert dialog.apply.isEnabled()
    dialog.apply_plan()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.batch_result is not None
    assert dialog.batch_result.status == "Completed", dialog.status.text()
    assert threads and all(thread != ui_thread for thread in threads)
    assert [
        v for k, v in read_prefix_tags(tagged_file).tags.values if k == "ARTIST"
    ] == [
        "New first",
        "New second",
    ]


def test_common_form_keeps_repeated_values_and_uses_review(
    dialog: TagFilesDialog, qtbot: QtBot, tagged_file: Path
) -> None:
    dialog.field.setCurrentText("ARTIST")
    dialog.action.setCurrentIndex(1)
    dialog.values.set_values(("First artist", "Second artist"))
    dialog.change_field()
    assert dialog.common.fields["ARTIST"].isReadOnly()
    dialog.common.value_buttons["ARTIST"].click()
    assert dialog.pages.currentIndex() == 1
    assert dialog.field.currentText() == "ARTIST"
    assert dialog.values.values() == ("First artist", "Second artist")

    dialog.pages.setCurrentIndex(0)
    title = dialog.common.fields["TITLE"]
    title.selectAll()
    qtbot.keyClicks(title, "A new title")
    assert not dialog.apply.isEnabled()
    assert read_prefix_tags(tagged_file).tags != dialog.edits[tagged_file].apply(
        dialog.files[0].metadata.tags
    )
    dialog.prepare()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.plan is not None, dialog.status.text()
    dialog.apply_plan()
    qtbot.waitUntil(lambda: not dialog.busy)
    result = read_prefix_tags(tagged_file).tags.values
    assert ("TITLE", "A new title") in result
    assert [value for key, value in result if key == "ARTIST"] == [
        "First artist",
        "Second artist",
    ]


def test_entry_opens_independent_window_without_stopping_playback(
    qtbot: QtBot, tagged_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = MainWindow(settings=Preferences(tagged_file.parent / "current.cfg"))
    qtbot.addWidget(main)
    main.show()
    monkeypatch.setattr(
        tag_files.QFileDialog,
        "getOpenFileNames",
        lambda *_args: ([str(tagged_file)], ""),
    )
    monkeypatch.setattr(
        main.controller.playback,
        "handoff",
        lambda *_args: pytest.fail("File tagging must not take over disc playback"),
    )
    tag_files.show_tag_editor(main.controller)
    assert main.active_dialog is None
    assert len(main.document_windows) == 1
    editor = main.document_windows[0]
    assert isinstance(editor, TagFilesDialog)
    assert editor.windowModality() == Qt.WindowModality.NonModal
    qtbot.waitUntil(lambda: bool(editor.files) and not editor.busy)
    main.close()
    qtbot.waitUntil(lambda: not main.isVisible())


def test_common_field_draft_stays_with_original_selection(
    qtbot: QtBot, tagged_file: Path
) -> None:
    second = tagged_file.with_name("second" + tagged_file.suffix)
    copyfile(tagged_file, second)
    editor = TagFilesDialog(
        (tagged_file, second), Preferences(tagged_file.parent / "current.cfg")
    )
    qtbot.addWidget(editor)
    editor.show()
    qtbot.waitUntil(lambda: bool(editor.files) and not editor.busy)
    editor.table.clearSelection()
    editor.row_item(0).setSelected(True)
    title = editor.common.fields["TITLE"]
    title.selectAll()
    qtbot.keyClicks(title, "Only the first file")
    assert editor._pending_common

    editor.row_item(0).setSelected(False)
    editor.row_item(1).setSelected(True)
    assert not editor._pending_common
    assert second not in editor.edits
    assert ("TITLE", "Only the first file") in editor.edits[tagged_file].apply(
        editor.files[0].metadata.tags
    ).values
    assert editor.common.fields["TITLE"].text() == "Original"
    editor.reject()


@pytest.mark.parametrize("via_button", (False, True))
def test_common_edits_refresh_individual_values_for_same_field(
    dialog: TagFilesDialog, qtbot: QtBot, via_button: bool
) -> None:
    assert dialog.field.currentText() == "TITLE"
    title = dialog.common.fields["TITLE"]
    title.selectAll()
    qtbot.keyClicks(title, "Changed title")
    if via_button:
        dialog.common.value_buttons["TITLE"].click()
    else:
        dialog.pages.setCurrentIndex(1)
    assert dialog.values.values() == ("Changed title",)
    dialog.action.setCurrentIndex(1)
    dialog.change_field()
    assert ("TITLE", "Changed title") in dialog.edits[dialog.files[0].path].apply(
        dialog.files[0].metadata.tags
    ).values


def test_other_common_edit_keeps_pending_individual_values(
    dialog: TagFilesDialog, qtbot: QtBot
) -> None:
    dialog.pages.setCurrentIndex(1)
    dialog.field.setCurrentText("ARTIST")
    dialog.action.setCurrentIndex(1)
    dialog.values.set_values(("Pending artist", "Another artist"))
    dialog.pages.setCurrentIndex(0)
    title = dialog.common.fields["TITLE"]
    title.selectAll()
    qtbot.keyClicks(title, "Changed title")
    dialog.pages.setCurrentIndex(1)
    assert dialog.action.currentIndex() == 1
    assert dialog.values.values() == ("Pending artist", "Another artist")
    dialog.change_field()
    result = dialog.edits[dialog.files[0].path].apply(dialog.files[0].metadata.tags)
    assert ("TITLE", "Changed title") in result.values
    assert ("ARTIST", "Pending artist") in result.values


def test_naming_or_field_change_invalidates_review(
    dialog: TagFilesDialog, qtbot: QtBot
) -> None:
    dialog.prepare()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.plan is not None
    dialog.rename.setChecked(True)
    assert dialog.plan is None
    assert not dialog.apply.isEnabled()
    dialog.filename.setText("Renamed")
    dialog.prepare()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.plan is not None
    dialog.action.setCurrentIndex(2)
    dialog.change_field()
    assert dialog.plan is None
    assert not dialog.apply.isEnabled()


@pytest.mark.parametrize("name", ("ALBUM ", " ALBUM"))
@pytest.mark.parametrize("action", (1, 2))
def test_selected_field_keeps_whitespace_in_its_name(
    qtbot: QtBot, tagged_file: Path, tmp_path: Path, name: str, action: int
) -> None:
    if tagged_file.suffix == ".flac":
        from mutagen.flac import FLAC

        tags = FLAC(tagged_file)
        tags[name] = ["Separate field"]
        tags.save()
    else:
        from mutagen.id3 import ID3, TXXX

        tags = ID3(tagged_file)
        tags.add(TXXX(encoding=3, desc=name, text=["Separate field"]))
        tags.save(tagged_file, v2_version=4)

    original = read_prefix_tags(tagged_file)
    audio = tagged_file.read_bytes()[original.audio_start :]
    dialog = TagFilesDialog((tagged_file,), Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: bool(dialog.files) and not dialog.busy)

    dialog.field.setCurrentIndex(dialog.field.findText(name))
    assert dialog.field.currentText() == name
    assert dialog.values.values() == ("Separate field",)
    dialog.action.setCurrentIndex(action)
    if action == 1:
        dialog.values.set_values(("Replacement",))
    dialog.change_field()
    assert dialog.edits[tagged_file].fields[0].name == name

    dialog.field.setCurrentText("ALBUM")
    assert dialog.values.values() == ("Album",)
    dialog.prepare()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.plan is not None, dialog.status.text()
    dialog.apply_plan()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.batch_result is not None
    assert dialog.batch_result.status == "Completed", dialog.status.text()

    result = read_prefix_tags(tagged_file)
    assert ("ALBUM", "Album") in result.tags.values
    selected_values = tuple(value for key, value in result.tags.values if key == name)
    assert selected_values == (("Replacement",) if action == 1 else ())
    assert tagged_file.read_bytes()[result.audio_start :] == audio
    dialog.reject()


def test_artwork_previews_existing_images_off_ui(
    dialog: TagFilesDialog, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openaudiocopy.ui.tagging import artwork

    ui_thread = get_ident()
    threads = []
    preview = artwork.thumbnail

    def tracked(picture: AudioPicture) -> QImage:
        threads.append(get_ident())
        return preview(picture)

    monkeypatch.setattr(artwork, "thumbnail", tracked)
    images = ArtworkDialog(dialog.files[0].metadata.tags.pictures, dialog)
    qtbot.addWidget(images)
    images.show()
    qtbot.waitUntil(lambda: bool(images.thumbnails) and not images.busy)
    assert threads and all(thread != ui_thread for thread in threads)
    assert not images.preview.pixmap().isNull()
    images.list.setCurrentRow(1)
    assert not images.preview.pixmap().isNull()
    assert images.role.currentIndex() == 4
    images.reject()


def test_closing_waits_for_worker_before_dismissing(
    dialog: TagFilesDialog, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = Event()
    cancelled = Event()
    release = Event()

    def slow(
        files: object, edits: object, cancel: CancellationToken, **kwargs: object
    ) -> None:
        started.set()
        try:
            while not cancel.cancelled:
                release.wait(0.01)
            cancelled.set()
            release.wait(3)
            cancel.check()
        finally:
            release.set()

    monkeypatch.setattr(window, "prepare_changes", slow)
    dialog.prepare()
    qtbot.waitUntil(started.is_set)
    dialog.reject()
    qtbot.waitUntil(cancelled.is_set)
    assert dialog.isVisible()
    release.set()
    qtbot.waitUntil(lambda: not dialog.busy and not dialog.isVisible())


@pytest.mark.parametrize(
    "values",
    (("First line\nSecond line",), ("First line\nSecond line", "Separate comment")),
)
def test_multiline_value_edit_preserves_value_boundaries(
    qtbot: QtBot, tagged_file: Path, tmp_path: Path, values: tuple[str, ...]
) -> None:
    from openaudiocopy.application.tagging.job import apply_changes
    from openaudiocopy.application.tagging.prepare import prepare_changes, scan_files
    from openaudiocopy.core.tagging.model import FieldEdit, TagEdit

    token = CancellationToken()
    edit = TagEdit((FieldEdit("COMMENT", values),))
    result = apply_changes(
        prepare_changes(scan_files((tagged_file,), token), {tagged_file: edit}, token),
        token,
    )
    assert result.status == "Completed", result.error
    before = read_prefix_tags(tagged_file)
    audio = tagged_file.read_bytes()[before.audio_start :]
    editor = TagFilesDialog((tagged_file,), Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(editor)
    editor.show()
    try:
        qtbot.waitUntil(lambda: bool(editor.files) and not editor.busy)
        editor.field.setCurrentText("COMMENT")
        assert editor.values.values() == values
        assert editor.values.list.count() == len(values)
        editor.action.setCurrentIndex(1)
        editor.values.text.setPlainText("First line\nChanged line")
        if len(values) > 1:
            editor.values.list.setCurrentRow(1)
            assert editor.values.text.toPlainText() == "Separate comment"
            editor.values.list.setCurrentRow(0)
            assert editor.values.text.toPlainText() == "First line\nChanged line"
        editor.change_field()
        editor.prepare()
        qtbot.waitUntil(lambda: not editor.busy)
        assert editor.plan is not None, editor.status.text()
        editor.apply_plan()
        qtbot.waitUntil(lambda: not editor.busy)
        assert editor.batch_result is not None
        assert editor.batch_result.status == "Completed", editor.status.text()
        after = read_prefix_tags(tagged_file)
        actual = tuple(value for name, value in after.tags.values if name == "COMMENT")
        assert actual == ("First line\nChanged line",) + values[1:]
        assert tagged_file.read_bytes()[after.audio_start :] == audio
    finally:
        editor.reject()
        qtbot.waitUntil(lambda: not editor.busy)


def test_value_editor_adds_and_removes_values_without_splitting_lines(
    qtbot: QtBot,
) -> None:
    from openaudiocopy.ui.tagging.values import TagValuesEditor

    values = TagValuesEditor()
    qtbot.addWidget(values)
    values.set_values(("first\nline", "second\nline"))
    values.add.click()
    values.text.setPlainText("third\nline")
    assert values.values() == ("first\nline", "second\nline", "third\nline")
    values.list.setCurrentRow(1)
    values.remove.click()
    assert values.values() == ("first\nline", "third\nline")
    values.list.setCurrentRow(0)
    values.text.clear()
    assert values.values() == ("", "third\nline")


def test_combined_artwork_limit_keeps_dialog_open_and_editable(
    dialog: TagFilesDialog, qtbot: QtBot
) -> None:
    from encoding.helpers import PNG

    data = PNG + bytes(17 * 1024 * 1024 - len(PNG))
    first = AudioPicture(data, description="First")
    second = AudioPicture(data, description="Second")
    original = dict(dialog.edits)
    dialog.change_artwork()
    images = dialog._artwork_dialog
    assert images is not None
    qtbot.waitUntil(lambda: not images.busy and images.use.isEnabled())
    images.pictures = [first, second]
    images.refresh()
    images.use.click()
    assert images.isVisible()
    assert "32 MiB" in images.status.text()
    assert dialog._artwork_dialog is images
    assert dialog.edits == original
    assert images.remove.isEnabled()
    images.remove.click()
    images.use.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.fields_panel.isEnabled()
    assert dialog.review.isEnabled()
    assert all(edit.pictures == (second,) for edit in dialog.edits.values())


def test_artwork_add_reports_combined_limit_before_adding_image(
    dialog: TagFilesDialog,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from encoding.helpers import PNG
    from PySide6.QtWidgets import QFileDialog

    data = PNG + bytes(17 * 1024 * 1024 - len(PNG))
    path = tmp_path / "large.png"
    path.write_bytes(data)
    dialog.change_artwork()
    images = dialog._artwork_dialog
    assert images is not None
    qtbot.waitUntil(lambda: not images.busy and images.use.isEnabled())
    images.pictures = [AudioPicture(data)]
    images.refresh()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    images.add.click()
    qtbot.waitUntil(lambda: not images.busy)
    assert "32 MiB" in images.status.text()
    assert len(images.pictures) == 1
    assert images.use.isEnabled()
    assert images.remove.isEnabled()
    images.reject()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.fields_panel.isEnabled()
    assert dialog.review.isEnabled()
    assert not dialog.edits


def test_parent_recovers_if_artwork_completion_validation_fails(
    dialog: TagFilesDialog, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialog.change_artwork()
    images = dialog._artwork_dialog
    assert images is not None
    qtbot.waitUntil(lambda: not images.busy and images.use.isEnabled())

    def refused(*_args: object, **_kwargs: object) -> None:
        raise ValueError("Artwork change rejected")

    monkeypatch.setattr(window, "replace", refused)
    images.use.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert "Artwork change rejected" in dialog.status.text()
    assert not dialog.edits
    assert dialog.fields_panel.isEnabled()
    assert dialog.review.isEnabled()


def test_invalid_combined_tag_count_does_not_leave_pending_changes(
    dialog: TagFilesDialog,
) -> None:
    original = dict(dialog.edits)
    dialog.field.setCurrentText("COMMENT")
    dialog.action.setCurrentIndex(1)
    dialog.values.set_values(tuple(f"Comment {i}" for i in range(256)))
    dialog.change_field()
    assert "256" in dialog.status.text()
    assert dialog.edits == original
    assert dialog.review.isEnabled()
    dialog.values.set_values(("First line\nSecond line",))
    dialog.change_field()
    assert dialog.edits[dialog.files[0].path].fields[0].values == (
        "First line\nSecond line",
    )
