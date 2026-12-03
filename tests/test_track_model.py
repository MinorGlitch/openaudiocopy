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


def test_moved_tracks_keep_their_numbers_checkmarks_and_highlight(
    qtbot: QtBot,
) -> None:
    model = TrackModel()
    tester = QAbstractItemModelTester(
        model, QAbstractItemModelTester.FailureReportingMode.Fatal
    )
    model.replace(demo_disc().tracks)
    view = TrackView(model)
    qtbot.addWidget(view)
    view.selectionModel().select(
        model.index(1, 0),
        QItemSelectionModel.SelectionFlag.Select
        | QItemSelectionModel.SelectionFlag.Rows,
    )
    model.tracks[1].checked = False

    # Track 2 dragged onto track 4 takes its place, as in EAC.
    model.move_rows([1], 4)
    assert [track.number for track in model.tracks[:5]] == [1, 3, 4, 2, 5]
    assert view.selected_rows() == [3]
    assert not model.tracks[3].checked
    assert model.data(model.index(3, Column.TRACK)) == "02"

    # Several highlighted tracks move together, in their order.
    model.move_rows([2, 3], 0)
    assert [track.number for track in model.tracks[:5]] == [4, 2, 1, 3, 5]
    assert tester.model() is model


def test_reordering_keeps_the_discs_own_track_list(qtbot: QtBot) -> None:
    disc = demo_disc()
    model = TrackModel()
    model.replace(disc.tracks)
    model.move_rows([0], len(model.tracks))
    assert disc.tracks is model.tracks
    assert disc.tracks[-1].number == 1


def test_columns_follow_eacs_order_and_values(qtbot: QtBot) -> None:
    from openaudiocopy.core.models.encoding import (
        BitrateMode,
        FlacSettings,
        Mp3Settings,
        OutputPreset,
        WaveSettings,
    )
    from openaudiocopy.ui.models.tracks import HEADERS

    assert HEADERS[:14] == (
        "Track",
        "Title",
        "Artist",
        "Composer",
        "Lyrics",
        "Start",
        "Length",
        "Gap",
        "Size",
        "Compr. Size",
        "Read CRC",
        "Test CRC",
        "CRC",
        "Pre-Emphasis",
    )
    model = TrackModel()
    model.replace(demo_disc().tracks)
    track = model.tracks[0]
    track.length_frames = 4500  # one minute
    track.tags = (("LYRICS", "First line\nSecond line"),)

    def cell(column: Column) -> object:
        return model.data(model.index(0, column))

    # 10,584,000 bytes: 10.09 MiB, cut off rather than rounded.
    assert cell(Column.SIZE) == "10.09 MB"
    assert cell(Column.LYRICS) == "First line"

    assert cell(Column.COMPRESSED) == ""
    preset = OutputPreset(settings=Mp3Settings(mode=BitrateMode.CBR, bitrate_kbps=320))
    model.output_preset = lambda: preset
    assert cell(Column.COMPRESSED) == "2.28 MB"  # 2,400,000 bytes
    model.output_preset = lambda: OutputPreset(settings=WaveSettings())
    assert cell(Column.COMPRESSED) == "10.09 MB"
    model.output_preset = lambda: OutputPreset(settings=FlacSettings())
    assert cell(Column.COMPRESSED) == ""

    assert cell(Column.CRC) == ""
    track.copy_crc = track.test_crc = "1A2B3C4D"
    assert cell(Column.CRC) == "OK"
    track.test_crc = "00000001"
    assert cell(Column.CRC) == "#"

    assert cell(Column.PRE_EMPHASIS) == ""
    track.pre_emphasis = True
    assert cell(Column.PRE_EMPHASIS) == "Yes"
    track.pre_emphasis = False
    assert cell(Column.PRE_EMPHASIS) == "No"


def test_a_click_on_the_lyrics_cell_asks_to_edit_them(qtbot: QtBot) -> None:
    model = TrackModel()
    model.replace(demo_disc().tracks)
    view = TrackView(model)
    qtbot.addWidget(view)
    view.show()
    rect = view.visualRect(model.index(2, Column.LYRICS))
    with qtbot.waitSignal(view.lyrics_requested) as signal:
        qtbot.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    assert signal.args == [2]
