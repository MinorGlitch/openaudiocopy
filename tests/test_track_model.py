"""Track editing and sorting must preserve disc identity and extraction choices."""

from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtTest import QAbstractItemModelTester
from pytestqt.qtbot import QtBot

from openaudiocopy.ui.models.tracks import Column, TrackModel
from openaudiocopy.ui.state import demo_disc
from openaudiocopy.ui.widgets.track_view import TrackView


def test_qt_model_contract_and_editing(qtbot: QtBot) -> None:
    model = TrackModel()
    tester = QAbstractItemModelTester(
        model, QAbstractItemModelTester.FailureReportingMode.Fatal
    )
    model.replace(demo_disc().tracks)
    title = model.index(2, Column.TITLE)

    assert model.setData(title, "Renamed track")
    assert model.tracks[2].title == "Renamed track"
    assert not model.setData(model.index(2, Column.LENGTH), "00:01.00")
    assert tester.model() is model


def test_sort_keeps_checkmarks_and_highlight_on_the_same_track(qtbot: QtBot) -> None:
    model = TrackModel()
    model.replace(demo_disc().tracks)
    view = TrackView(model)
    qtbot.addWidget(view)

    selection = view.selectionModel()
    selection.select(
        model.index(0, 0),
        QItemSelectionModel.SelectionFlag.Select
        | QItemSelectionModel.SelectionFlag.Rows,
    )

    original = model.tracks[0]
    original.checked = False

    model.sort(Column.TITLE)
    selected = model.tracks[selection.selectedRows()[0].row()]

    assert selected is original
    assert not selected.checked
    assert selected.number == 1


def test_space_toggles_highlighted_rows_without_affecting_other_tracks(
    qtbot: QtBot,
) -> None:
    model = TrackModel()
    model.replace(demo_disc().tracks)
    view = TrackView(model)
    qtbot.addWidget(view)
    view.show()

    for row in (1, 4):
        view.selectionModel().select(
            model.index(row, 0),
            QItemSelectionModel.SelectionFlag.Select
            | QItemSelectionModel.SelectionFlag.Rows,
        )

    qtbot.keyClick(view, Qt.Key.Key_Space)

    assert not model.tracks[1].checked
    assert not model.tracks[4].checked
    assert all(track.checked for i, track in enumerate(model.tracks) if i not in (1, 4))

    qtbot.keyClick(view, Qt.Key.Key_Space)

    assert all(track.checked for track in model.tracks)
