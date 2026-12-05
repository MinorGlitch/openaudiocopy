"""EAC's questions before writing short tracks or past a disc's capacity."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox, QWidget
from pytestqt.qtbot import QtBot
from support.writing import wave_file

from openaudiocopy.application.writing.project import OpenProject, open_files
from openaudiocopy.application.writing.service import WriteResult, WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.devices import WriteOptions, write_limits
from openaudiocopy.core.writing.disc_types import DiscType
from openaudiocopy.core.writing.model import plan_disc
from openaudiocopy.demo.writing import CONDITIONS, VirtualWriter
from openaudiocopy.ui.writing import limits
from openaudiocopy.ui.writing.limits import Answers, ask_write_limits


def service_for(
    tmp_path: Path, sectors: int, capacity: int | None = None
) -> tuple[WritingService, VirtualWriter, OpenProject]:
    source = tmp_path / "audio.wav"
    wave_file(source, sectors * 588)
    backend = VirtualWriter(tmp_path / "recorder")
    if capacity is not None:
        backend.media = replace(backend.media, capacity=capacity)
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    return service, backend, open_files((source,), CancellationToken())


def write(
    service: WritingService,
    backend: VirtualWriter,
    opened: OpenProject,
    *,
    short_tracks: bool = False,
    overburn: bool = False,
    leave_open: bool = False,
) -> WriteResult:
    token = CancellationToken()
    media = service.inspect(backend.recorder, token)
    options = WriteOptions(
        short_tracks=short_tracks, overburn=overburn, leave_open=leave_open
    )
    return service.write(opened, media, options, token, lambda _: None)


def test_a_short_track_is_written_only_when_the_limit_is_ignored(
    tmp_path: Path,
) -> None:
    service, backend, opened = service_for(tmp_path, 200)

    refused = write(service, backend, opened)
    assert not refused.written and "shorter than 4 seconds" in refused.error

    written = write(service, backend, opened, short_tracks=True)
    assert written.written, written.error
    assert written.verification_status == "Matched"


def test_overburn_writes_past_the_nominal_capacity_when_asked(
    tmp_path: Path,
) -> None:
    service, backend, opened = service_for(tmp_path, 600, capacity=400)

    refused = write(service, backend, opened)
    assert not refused.written and "capacity" in refused.error

    written = write(service, backend, opened, overburn=True)
    assert written.written and written.verification_status == "Matched"


def test_a_disc_written_past_its_capacity_is_never_left_open(
    tmp_path: Path,
) -> None:
    service, backend, opened = service_for(tmp_path, 600, capacity=400)

    result = write(service, backend, opened, overburn=True, leave_open=True)

    assert not result.written
    assert result.error == "A CD written past its capacity cannot be left open"


def test_a_disc_stops_accepting_audio_past_its_real_capacity(
    tmp_path: Path,
) -> None:
    service, backend, opened = service_for(tmp_path, 8000)
    backend.insert(CONDITIONS[3], CancellationToken())
    result = write(service, backend, opened, overburn=True)
    assert not result.written and "disc is full" in result.error


def test_which_questions_come_before_a_write(tmp_path: Path) -> None:
    service, backend, opened = service_for(tmp_path, 600, capacity=400)
    media = service.inspect(backend.recorder, CancellationToken())
    plan = plan_disc(opened.project)
    tested = DiscType("Tested", "", nominal=400, overburn=700)

    untested = write_limits(plan, media, None)
    assert untested.past_nominal and untested.past_untested
    assert untested.past_tested is None

    # Within a tested overburn capacity, EAC writes without asking.
    within = write_limits(plan, media, tested)
    assert within.past_nominal and not within.past_untested
    assert within.past_tested is None

    small = replace(tested, overburn=500)
    assert write_limits(plan, media, small).past_tested == small


def test_the_questions_are_asked_in_eacs_words(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, backend, opened = service_for(tmp_path, 200, capacity=100)
    media = service.inspect(backend.recorder, CancellationToken())
    plan = plan_disc(opened.project)
    parent = QWidget()
    qtbot.addWidget(parent)
    asked: list[str] = []

    def answer(
        reply: QMessageBox.StandardButton,
    ) -> Callable[..., QMessageBox.StandardButton]:
        def question(
            _parent: QWidget, _title: str, text: str, *_: object
        ) -> QMessageBox.StandardButton:
            asked.append(text)
            return reply

        return question

    monkeypatch.setattr(QMessageBox, "question", answer(QMessageBox.StandardButton.Yes))
    assert ask_write_limits(parent, plan, media, None) == Answers(True, True)
    assert asked == [limits.SHORT_TRACKS, limits.UNTESTED]

    asked.clear()
    tested = DiscType("Brand 80", "", nominal=100, overburn=150)
    ask_write_limits(parent, plan, media, tested)
    assert "This 'Brand 80' CD-R has a tested maximum capacity" in asked[1]

    monkeypatch.setattr(QMessageBox, "question", answer(QMessageBox.StandardButton.No))
    assert ask_write_limits(parent, plan, media, None) is None

    # A recorder that cannot overburn is said so, not asked.
    warnings: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "warning", lambda _p, _t, text, *_: warnings.append(text)
    )
    monkeypatch.setattr(QMessageBox, "question", answer(QMessageBox.StandardButton.Yes))
    cannot = replace(media, capabilities=replace(media.capabilities, overburn=False))
    assert ask_write_limits(parent, plan, cannot, None) is None
    assert warnings and "cannot write past" in warnings[0]
