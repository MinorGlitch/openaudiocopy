"""Repair requests stay scoped to their source and survive accepted conversion."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event

import numpy as np
import pytest
from playback.test_playback import player, region
from PySide6.QtWidgets import QFileDialog, QMessageBox
from pytestqt.qtbot import QtBot

from openaudiocopy.application.editor.document import AudioDocument
from openaudiocopy.application.editor.opening import ConversionOffer
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.effects import GlitchRepair
from openaudiocopy.core.models.pcm import PcmFormat
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.ui.editor import opening
from openaudiocopy.ui.editor.window import EditorWindow

from .test_import_conversion import write_audio


def repair_file(
    tmp_path: Path, suffix: str, *, frames: int = 1200, rate: int = 44100
) -> Path:
    samples = np.column_stack((100 + np.arange(frames), -200 - np.arange(frames)))
    samples[50, 0] = 32767
    if frames > 700:
        samples[587, 0] = 32767
        samples[700, 1] = -32768
    return write_audio(
        tmp_path / ("source" + suffix), PcmFormat(rate, 2, 24), samples / 32768
    )


@contextmanager
def repair_editor(
    qtbot: QtBot, path: Path, selection: SampleRange
) -> Iterator[EditorWindow]:
    with player(qtbot) as (service, _outputs):
        editor = EditorWindow(
            path,
            service,
            source_copy=True,
            selection=selection,
            initial_effect=GlitchRepair(1024),
            initial_effect_name="Glitch Removal",
        )
        qtbot.addWidget(editor)
        editor.show()
        try:
            yield editor
        finally:
            editor.reject()
            qtbot.waitUntil(lambda: editor._dismissed, timeout=10000)


@pytest.fixture(autouse=True)
def discard_on_close(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Discard
    )


@pytest.mark.parametrize("suffix", [".wav", ".flac"])
def test_conversion_preserves_requested_repair_and_original_file(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
) -> None:
    path = repair_file(tmp_path, suffix)
    original = path.read_bytes()
    monkeypatch.setattr(
        opening, "confirm_conversion", lambda _parent, _offer, respond: respond(True)
    )
    selected = region(400, 900)
    with repair_editor(qtbot, path, selected) as editor:
        qtbot.waitUntil(
            lambda: editor.preview is not None and not editor.busy, timeout=15000
        )
        assert editor.document is not None and editor.preview is not None
        before, after = editor.preview.before, editor.preview.after
        cancel = CancellationToken()
        assert editor.selected_region() == selected
        assert editor._operation_region == selected
        assert editor.initial_selection is None
        assert editor.initial_effect is None
        assert before.read(0, 400, cancel) == after.read(0, 400, cancel)
        assert before.read(900, 300, cancel) == after.read(900, 300, cancel)
        assert before.read(587, 1, cancel) != after.read(587, 1, cancel)
        assert path.read_bytes() == original


@pytest.mark.parametrize("suffix", [".wav", ".flac"])
@pytest.mark.parametrize(
    "selected", [region(400, 900), region(50, 900), region(60, 60)]
)
def test_conversion_does_not_turn_stale_or_empty_range_into_whole_file(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
    selected: SampleRange,
) -> None:
    path = repair_file(tmp_path, suffix, frames=120)
    original = path.read_bytes()
    monkeypatch.setattr(
        opening, "confirm_conversion", lambda _parent, _offer, respond: respond(True)
    )
    with repair_editor(qtbot, path, selected) as editor:
        # Wait for the constructor's queued open to finish, not the initial idle state.
        qtbot.waitUntil(lambda: editor._operation != "", timeout=15000)
        qtbot.waitUntil(lambda: not editor.busy, timeout=15000)
        assert editor.preview is None
        assert "range" in editor.status.text().lower()
        assert editor.initial_effect is None
        assert path.read_bytes() == original


@pytest.mark.parametrize(
    "frames,selected",
    [
        (160, region(149, 161)),
        (1200, region(400, 401)),
    ],
)
def test_rounding_cannot_make_an_invalid_repair_range_usable(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    frames: int,
    selected: SampleRange,
) -> None:
    path = repair_file(tmp_path, ".wav", frames=frames, rate=384000)
    confirmations = []

    def confirm(
        _parent: object, offer: ConversionOffer, respond: Callable[[bool], None]
    ) -> None:
        confirmations.append(offer)
        respond(True)

    monkeypatch.setattr(opening, "confirm_conversion", confirm)
    with repair_editor(qtbot, path, selected) as editor:
        qtbot.waitUntil(lambda: editor._operation != "", timeout=10000)
        qtbot.waitUntil(lambda: not editor.busy, timeout=10000)
        assert editor.preview is None
        assert editor.initial_effect is None
        assert "range" in editor.status.text().lower()
        assert not confirmations


@pytest.mark.parametrize(
    "rate,expected", [(22050, region(800, 1800)), (88200, region(200, 450))]
)
def test_resampling_maps_selection_to_converted_sample_positions(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rate: int,
    expected: SampleRange,
) -> None:
    path = repair_file(tmp_path, ".wav", rate=rate)
    monkeypatch.setattr(
        opening, "confirm_conversion", lambda _parent, _offer, respond: respond(True)
    )
    with repair_editor(qtbot, path, region(400, 900)) as editor:
        qtbot.waitUntil(
            lambda: editor.preview is not None and not editor.busy, timeout=15000
        )
        assert editor.selected_region() == expected
        assert editor._operation_region == expected
        assert editor.preview is not None
        before, after = editor.preview.before, editor.preview.after
        cancel = CancellationToken()
        assert before.read(0, expected.start, cancel) == after.read(
            0, expected.start, cancel
        )
        assert before.read(
            expected.end, before.frames - expected.end, cancel
        ) == after.read(expected.end, after.frames - expected.end, cancel)


@pytest.mark.parametrize("failure", ["missing", "declined", "failed", "cancelled"])
@pytest.mark.parametrize("use_example", [False, True])
def test_abandoned_repair_never_follows_another_open(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
    use_example: bool,
) -> None:
    path = (
        tmp_path / "missing.wav"
        if failure == "missing"
        else repair_file(tmp_path, ".wav")
    )
    monkeypatch.setattr(
        opening,
        "confirm_conversion",
        lambda _parent, _offer, respond: respond(failure != "declined"),
    )
    real_convert = opening.convert_document
    started = Event()

    def fail_conversion(
        _offer: ConversionOffer,
        cancel: CancellationToken,
        *_args: object,
        **_kwargs: object,
    ) -> AudioDocument:
        started.set()
        if failure == "cancelled":
            cancel.wait(5)
            cancel.check()
        raise OSError("Injected conversion failure")

    if failure in ("failed", "cancelled"):
        monkeypatch.setattr(opening, "convert_document", fail_conversion)
    with repair_editor(qtbot, path, region(400, 900)) as editor:
        qtbot.waitUntil(lambda: editor._operation != "", timeout=10000)
        if failure == "cancelled":
            qtbot.waitUntil(started.is_set, timeout=10000)
            editor.cancel_button.click()
        qtbot.waitUntil(lambda: not editor.busy, timeout=10000)
        assert editor.initial_effect is None
        assert editor.initial_selection is None
        assert editor.preview is None
        monkeypatch.setattr(opening, "convert_document", real_convert)
        if use_example:
            editor.load_example()
        else:
            other = tmp_path / "another.wav"
            write_audio(other, PcmFormat(44100, 2, 16), np.zeros((1200, 2)))
            monkeypatch.setattr(
                QFileDialog, "getOpenFileName", lambda *_: (str(other), "")
            )
            editor.open_file()
        qtbot.waitUntil(
            lambda: editor.document is not None and not editor.busy, timeout=15000
        )
        assert editor.preview is None
        assert editor._operation_region is None
