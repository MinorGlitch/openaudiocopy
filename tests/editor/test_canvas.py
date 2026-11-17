"""Cached plotting preserves positions while replacing bounded analysis strips."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QRect
from PySide6.QtGui import QImage
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.editor.audio import AudioPiece, AudioSnapshot
from openaudiocopy.core.spectral import BALANCED, PeakEnvelope, PeakStrip, SpectralImage
from openaudiocopy.ui.editor import canvas_layers
from openaudiocopy.ui.editor.analysis import ViewData, ViewRequest, ViewStrip
from openaudiocopy.ui.editor.canvas import AudioCanvas
from openaudiocopy.ui.editor.canvas_export import write_export
from openaudiocopy.ui.editor.canvas_marks import CanvasMark


def data(first: int = 17, end: int = 16841, colour: int = 20) -> ViewData:
    audio = AudioSnapshot((AudioPiece(None, 0, 20000),))
    request = ViewRequest(audio, first, end, BALANCED, "linear")
    peaks = PeakEnvelope(
        first,
        end - first,
        1024,
        tuple(
            (-(index % 128) * 100, (index % 128) * 100 + 1024) for index in range(1024)
        ),
        tuple(
            (-(index % 128) * 90 - 1024, (index % 128) * 100) for index in range(1024)
        ),
    )
    width, height = 1024, 16
    rgb = bytes(
        component
        for row in range(height)
        for column in range(width)
        for component in ((colour + row) % 256, (column * 5 + 20) % 256, row * 3)
    )
    raster = SpectralImage(
        width, height, width * 3, rgb, height // 2, "linear", 0, 22050, -120, 0
    )
    columns = tuple(
        (
            first + index * (end - first) / width,
            first + (index + 1) * (end - first) / width,
        )
        for index in range(width)
    )
    return ViewData(request, peaks, raster, columns, False)


def strips(value: ViewData) -> tuple[ViewStrip, ...]:
    result = []
    for start in range(0, value.peaks.columns, 32):
        peaks = PeakStrip(
            value.peaks.first_frame,
            value.peaks.frames,
            value.peaks.columns,
            start,
            32,
            value.peaks.left[start : start + 32],
            value.peaks.right[start : start + 32],
        )
        result.append(ViewStrip(value.request, peaks=peaks))
    image = value.image
    for start in range(0, image.width, 32):
        rgb = b"".join(
            image.rgb[
                row * image.stride + start * 3 : row * image.stride + (start + 32) * 3
            ]
            for row in range(image.height)
        )
        raster = replace(image, width=32, stride=96, rgb=rgb)
        result.append(
            ViewStrip(
                value.request, image=raster, columns=value.columns[start : start + 32]
            )
        )
    return tuple(result)


def canvas(qtbot: QtBot, value: ViewData | None = None) -> AudioCanvas:
    widget = AudioCanvas()
    widget.resize(1120, 600)
    qtbot.addWidget(widget)
    widget.show()
    if value is not None:
        widget.set_data(value)
    return widget


@pytest.mark.parametrize("width", (420, 1117, 1120))
@pytest.mark.parametrize("ratio", (1.0, 2.0))
def test_streamed_plot_equals_complete_plot_without_final_rebuild(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, width: int, ratio: float
) -> None:
    value = data()
    complete = canvas(qtbot, value)
    streamed = canvas(qtbot)
    for widget in (complete, streamed):
        monkeypatch.setattr(widget, "devicePixelRatioF", lambda: ratio)
        widget.resize(width, 600)
    complete.set_data(value)
    streamed.begin_request(value.request)
    for strip in strips(value):
        streamed.add_strip(strip)
    assert streamed._plots == complete._plots

    def forbidden(*_args: object) -> None:
        raise AssertionError("A completed stream should reuse its plot pixels")

    monkeypatch.setattr(streamed, "_rebuild", forbidden)
    streamed.finish_data(value)
    assert streamed.data is value
    assert streamed._plots == complete._plots


def test_regeneration_retains_unreplaced_pixels_and_ignores_stale_strips(
    qtbot: QtBot,
) -> None:
    old = data()
    updated = data(colour=200)
    widget = canvas(qtbot, old)
    before = widget._plots.copy()
    widget.begin_request(updated.request)
    assert widget._plots == before
    spectral = next(strip for strip in strips(updated) if strip.image is not None)
    widget.add_strip(spectral)
    after = widget._plots.copy()
    assert after != before
    area = widget.plot_rect()
    right = QRect(
        round(area.left() + area.width() * 0.6),
        int(area.top()),
        100,
        int(area.height()),
    )
    assert after.copy(right) == before.copy(right)
    widget.add_strip(strips(old)[0])
    assert widget._plots == after
    with pytest.raises(ValueError, match="finish"):
        widget.export_snapshot()


def test_streamed_replacement_removes_previous_waveform_at_strip_boundaries(
    qtbot: QtBot,
) -> None:
    old = data()
    updated = data(colour=200)
    updated = replace(
        updated,
        peaks=replace(updated.peaks, left=((0, 0),) * 1024, right=((0, 0),) * 1024),
    )
    widget = canvas(qtbot, old)
    expected = canvas(qtbot, updated)
    widget.begin_request(updated.request)
    for strip in strips(updated):
        widget.add_strip(strip)
    widget.finish_data(updated)
    assert widget._plots == expected._plots


def test_repaints_blit_cached_plots_and_labels(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    widget = canvas(qtbot, data())
    widget.grab()
    axes_key, plots_key = widget._axes.cacheKey(), widget._plots.cacheKey()

    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("Repainting must not rebuild plot columns or labels")

    monkeypatch.setattr(canvas_layers, "paint_peaks", forbidden)
    monkeypatch.setattr(canvas_layers, "paint_spectrum", forbidden)
    monkeypatch.setattr(canvas_layers, "axes", forbidden)
    widget.playhead = 1000
    widget.selection = (400, 2500)
    widget.grab()
    widget.playhead = 5000
    widget.grab()
    assert widget._axes.cacheKey() == axes_key
    assert widget._plots.cacheKey() == plots_key


def test_playhead_only_invalidates_old_and_new_lines(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    widget = canvas(qtbot, data())
    dirty: list[QRect] = []
    monkeypatch.setattr(widget, "update", dirty.append)
    widget.playhead = 1000
    assert len(dirty) == 1 and dirty[0].width() <= 8
    dirty.clear()
    widget.playhead = 15000
    assert len(dirty) == 2
    assert all(rect.width() <= 8 for rect in dirty)
    dirty.clear()
    widget.playhead = 15000
    assert not dirty


def test_mode_range_resize_and_export_keep_exact_sample_coordinates(
    qtbot: QtBot, tmp_path: Path
) -> None:
    value = data()
    widget = canvas(qtbot, value)
    widget.mode = "Spectrogram"
    widget.resize(900, 500)
    qtbot.waitUntil(lambda: widget._geometry.width == 900)
    area = widget.plot_rect()
    assert widget.frame_at(area.left()) == value.request.first
    assert widget.frame_at(area.right()) == value.request.end
    widget.selection = (100, 200)
    snapshot = widget.export_snapshot()
    destination = tmp_path / "spectrum.png"
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(write_export, snapshot, destination, CancellationToken()).result()
    exported = QImage(str(destination))
    assert exported.width() == 1200 and exported.height() == 720
    assert exported.pixelColor(0, 0).name() == "#101010"
    previous = destination.read_bytes()
    token = CancellationToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        write_export(snapshot, destination, token)
    assert destination.read_bytes() == previous


def test_markers_are_channel_specific_and_do_not_rebuild_audio_or_axes(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    widget = canvas(qtbot, data())
    plot_key, axes_key = widget._plots.cacheKey(), widget._axes.cacheKey()

    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("Markers must not regenerate audio or axes")

    monkeypatch.setattr(canvas_layers, "paint_peaks", forbidden)
    monkeypatch.setattr(canvas_layers, "paint_spectrum", forbidden)
    monkeypatch.setattr(canvas_layers, "axes", forbidden)
    widget.set_marks((CanvasMark(2000, 4000, "Left pop", "pop", channels=1),))
    assert widget._mark_display is not None
    marks = widget._mark_display
    x = widget._geometry.x(3000)
    left = widget._geometry.panes[0][2]
    right = widget._geometry.panes[2][2]
    scale = marks.image.devicePixelRatio()
    assert (
        marks.image.pixelColor(int(x * scale), int(left.center().y() * scale)).alpha()
        > 0
    )
    assert (
        marks.image.pixelColor(int(x * scale), int(right.center().y() * scale)).alpha()
        == 0
    )
    assert marks.tooltip(x, left.center().y()) == "Left pop"
    assert marks.tooltip(x, right.center().y()) == ""
    assert widget._plots.cacheKey() == plot_key
    assert widget._axes.cacheKey() == axes_key
    assert widget.export_snapshot().marks == widget._marks
    marker_key = marks.image.cacheKey()
    widget.playhead = 2500
    widget.grab()
    assert widget._mark_display.image.cacheKey() == marker_key
    widget.set_marks(())
    assert not widget._mark_display.tooltips


def test_thousands_of_close_markers_keep_bounded_hover_text(qtbot: QtBot) -> None:
    widget = canvas(qtbot, data())
    widget.set_marks(
        tuple(CanvasMark(2000, 2001, f"Pop {index}", "pop") for index in range(4000))
    )
    assert widget._mark_display is not None
    display = widget._mark_display
    pane = widget._geometry.panes[0][2]
    text = display.tooltip(widget._geometry.x(2000), pane.center().y())
    assert "3992 more markers" in text
    assert len(text.splitlines()) == 9
    assert len(display.tooltips) <= 6
    widget.set_data(None)
    assert not widget._marks
