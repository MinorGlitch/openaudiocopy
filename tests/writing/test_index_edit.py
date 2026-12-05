"""EAC's Index Edit in the CD Layout Editor: rows, times, gaps, ISRC and flags."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QMessageBox
from pytestqt.qtbot import QtBot
from support.writing import writer

from openaudiocopy.application.writing.index_edit import (
    ILLEGAL_ISRC,
    INTERSECTS,
    ISRC_LENGTH_WRONG,
    RELATIVE_FORMAT,
    IndexRow,
    RowKind,
    check_isrc,
    index_rows,
    move_index,
    parse_time,
    set_flags,
    set_gap,
)
from openaudiocopy.application.writing.project import OpenProject
from openaudiocopy.core.writing.model import (
    AudioSlice,
    DiscProject,
    DiscTrack,
    plan_disc,
)
from openaudiocopy.ui.writing.dialogs import cd_time
from openaudiocopy.ui.writing.index_edit import MIXED_TIME, IndexEditDialog

SECTOR = 588
ISRC = "USRC17607839"


def silence(seconds: int) -> tuple[AudioSlice, ...]:
    return (AudioSlice(None, 0, seconds * 75 * SECTOR),)


def project() -> DiscProject:
    """A two-second gap of silence before track 1; track 2 starts its audio
    with a one-second INDEX 00 and has an INDEX 02 two seconds in."""
    return DiscProject(
        tracks=(
            DiscTrack(silence(10), pregap=150, title="One"),
            DiscTrack(
                silence(10),
                index_one=75 * SECTOR,
                indices=(150 * SECTOR,),
                title="Two",
                copy_permitted=True,
            ),
        )
    )


def rows_of(disc: DiscProject) -> tuple[IndexRow, ...]:
    return index_rows(plan_disc(disc))


def row(rows: tuple[IndexRow, ...], track: int, index: int) -> IndexRow:
    return next(item for item in rows if item.point == (track, index))


def test_rows_say_what_each_index_may_change() -> None:
    rows = rows_of(project())
    assert [(item.point, item.kind) for item in rows] == [
        ((0, 0), RowKind.GAP),
        ((0, 1), RowKind.FIXED),
        ((1, 0), RowKind.FIXED),
        ((1, 1), RowKind.TIMES),
        ((1, 2), RowKind.TIMES),
    ]
    # Relative times are positions in the track's audio.
    assert [item.relative for item in rows] == [0, 0, 0, 75, 150]
    gap = row(rows, 0, 0)
    assert gap.end - gap.start == 150
    # Every row ends where the next begins.
    assert all(a.end == b.start for a, b in zip(rows, rows[1:], strict=False))


def test_times_use_eacs_minutes_seconds_and_frames() -> None:
    assert parse_time("01:02.03") == (60 + 2) * 75 + 3
    assert parse_time(" 89:59.74 ") == (89 * 60 + 59) * 75 + 74
    for text in ("90:00.00", "00:60.00", "00:00.75", "1:2", "aa:bb.cc", ""):
        assert parse_time(text) is None


def test_moving_an_index_keeps_it_after_the_row_above() -> None:
    disc = project()
    rows = rows_of(disc)
    index_two = row(rows, 1, 2)

    moved = move_index(disc, rows, index_two, index_two.start + 10)
    assert moved.tracks[1].indices == (160 * SECTOR,)
    assert moved.tracks[0] == disc.tracks[0]

    index_one = row(rows, 1, 1)
    moved = move_index(disc, rows, index_one, index_one.start - 25)
    assert moved.tracks[1].index_one == 50 * SECTOR

    with pytest.raises(ValueError, match=INTERSECTS):
        move_index(disc, rows, index_two, index_one.start)
    with pytest.raises(ValueError):
        move_index(disc, rows, row(rows, 0, 1), 0)


def test_a_gap_changes_length_and_later_rows_follow() -> None:
    disc = project()
    rows = rows_of(disc)
    gap = row(rows, 0, 0)

    longer = set_gap(disc, gap, 225)
    assert longer.tracks[0].pregap == 225
    after = rows_of(longer)
    assert [b.start - a.start for a, b in zip(rows, after, strict=True)] == [
        0,
        75,
        75,
        75,
        75,
    ]

    assert set_gap(disc, gap, 0).tracks[0].pregap == 0
    with pytest.raises(ValueError):
        set_gap(disc, row(rows, 1, 1), 10)


def test_a_gap_cannot_shrink_into_recorded_audio() -> None:
    disc = replace(
        project(),
        tracks=(
            DiscTrack(silence(10), pregap=30, index_one=45 * SECTOR),
            project().tracks[1],
        ),
    )
    gap = row(rows_of(disc), 0, 0)
    assert gap.end - gap.start == 75
    assert set_gap(disc, gap, 45).tracks[0].pregap == 0
    with pytest.raises(ValueError):
        set_gap(disc, gap, 44)


def test_isrc_checks_follow_eac() -> None:
    assert check_isrc("") == ""
    assert check_isrc(" usrc17607839 ") == ISRC
    with pytest.raises(ValueError, match=ILLEGAL_ISRC):
        check_isrc("US-RC1760783")
    with pytest.raises(ValueError, match=ISRC_LENGTH_WRONG):
        check_isrc("USRC176078")


def test_a_mixed_flag_leaves_each_track_as_it_was() -> None:
    disc = project()
    unchanged = set_flags(disc, {0, 1}, copy_protected=None, pre_emphasis=None)
    assert unchanged == disc

    flagged = set_flags(disc, {0, 1}, copy_protected=True, pre_emphasis=True)
    assert [track.copy_permitted for track in flagged.tracks] == [False, False]
    assert [track.pre_emphasis for track in flagged.tracks] == [True, True]


def dialog(qtbot: QtBot, points: set[tuple[int, int]]) -> IndexEditDialog:
    disc = project()
    rows = rows_of(disc)
    selected = [item for item in rows if item.point in points]
    window = IndexEditDialog(disc, rows, selected)
    qtbot.addWidget(window)
    return window


def test_one_index_moves_by_relative_or_absolute_time(qtbot: QtBot) -> None:
    window = dialog(qtbot, {(1, 2)})
    assert window.track_number.text() == "02" and window.index.text() == "02"
    assert not window.track_number.isEnabled() and not window.index.isEnabled()
    assert window.relative.text() == "00:02.00"
    assert window.relative.isEnabled() and window.absolute.isEnabled()

    # Each time follows the other as it is typed.
    window.relative.textEdited.emit("00:03.00")
    assert window.row is not None
    assert window.absolute.text() == cd_time(window.row.start + 75)

    window.relative.setText("00:03.00")
    window.accept()
    assert window.result() == QDialog.DialogCode.Accepted
    assert window.result_project.tracks[1].indices == (225 * SECTOR,)


def test_a_gap_row_edits_its_length(qtbot: QtBot) -> None:
    window = dialog(qtbot, {(0, 0)})
    assert window.relative_label.text() == "Gap length :"
    assert window.relative.text() == "00:02.00"
    assert not window.absolute.isEnabled()

    window.relative.setText("00:05.00")
    window.accept()
    assert window.result_project.tracks[0].pregap == 375


def test_several_rows_share_isrc_and_three_state_flags(qtbot: QtBot) -> None:
    window = dialog(qtbot, {(0, 1), (1, 1)})
    assert window.track_number.text() == "-" and window.index.text() == "-"
    assert window.relative.text() == MIXED_TIME
    assert not window.relative.isEnabled()
    # Rows of two tracks have no one ISRC.
    assert not window.isrc.isEnabled()
    assert window.copy_protected.checkState() == Qt.CheckState.PartiallyChecked
    assert window.pre_emphasis.checkState() == Qt.CheckState.Unchecked
    assert not window.pre_emphasis.isTristate()

    window.pre_emphasis.setCheckState(Qt.CheckState.Checked)
    window.accept()
    edited = window.result_project
    assert [track.pre_emphasis for track in edited.tracks] == [True, True]
    assert [track.copy_permitted for track in edited.tracks] == [False, True]


def test_refusals_use_eacs_messages(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "warning", lambda _parent, _title, text: shown.append(text)
    )

    window = dialog(qtbot, {(1, 2)})
    window.isrc.setText("USRC176078")
    window.accept()
    window.isrc.setText(ISRC)
    window.relative.setText("0:3")
    window.accept()
    # Before INDEX 01: the absolute time follows the relative one typed.
    window.relative.setText("00:00.10")
    window.relative.textEdited.emit("00:00.10")
    window.accept()

    assert shown == [ISRC_LENGTH_WRONG, RELATIVE_FORMAT, INTERSECTS]
    assert window.result() != QDialog.DialogCode.Accepted
    assert window.result_project == project()


def test_layout_editor_edits_every_selected_row(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = writer(qtbot, tmp_path)
    window.set_project(OpenProject(project(), ()))
    window._select_points({(0, 1), (1, 1)})
    assert window.menu_actions["edit"].isEnabled()
    assert not window.menu_actions["track_properties"].isEnabled()

    def accept(dialog: IndexEditDialog) -> QDialog.DialogCode:
        dialog.copy_protected.setCheckState(Qt.CheckState.Unchecked)
        dialog.accept()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(IndexEditDialog, "exec", accept)
    window.menu_actions["edit"].trigger()
    assert window.opened is not None
    assert [track.copy_permitted for track in window.opened.project.tracks] == [
        True,
        True,
    ]
    assert window._selected_points() == {(0, 1), (1, 1)}
