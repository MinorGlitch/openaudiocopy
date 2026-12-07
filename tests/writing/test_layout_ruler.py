"""The time ruler under the Graphical CD Layout keeps its labels apart."""

from pathlib import Path

from pytestqt.qtbot import QtBot
from support.writing import wave_file

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.model import plan_disc
from openaudiocopy.ui.writing.layout import RULER_LABEL_GAP, DiscLayoutView


def test_ruler_labels_never_overlap_at_any_width(qtbot: QtBot, tmp_path: Path) -> None:
    paths = []
    for number in range(3):
        path = tmp_path / f"track{number}.wav"
        wave_file(path, 10 * 44100, value=1000 + number)
        paths.append(path)
    project = open_files(tuple(paths), CancellationToken()).project
    view = DiscLayoutView()
    qtbot.addWidget(view)
    view.set_plan(plan_disc(project))

    # Each width puts the ticks at a different distance from the left label,
    # which is pushed inward to stay inside the graph.
    for width in range(200, 1400, 7):
        view.resize(width, 96)
        labels = view.ruler_labels()

        assert labels[0][1] == "00:00.00"
        for (left, _), (right, _) in zip(labels, labels[1:], strict=False):
            assert right.left() - left.right() >= RULER_LABEL_GAP, width
