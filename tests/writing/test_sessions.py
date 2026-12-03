"""EAC's Close mode and first track number: sessions on a disc left open."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.writing import wave_file, writer

from openaudiocopy.application.writing.project import OpenProject, open_files
from openaudiocopy.application.writing.service import WriteResult, WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.devices import DiscStatus, WriteOptions
from openaudiocopy.core.writing.model import (
    FIRST_LEAD_OUT_SECTORS,
    LATER_LEAD_OUT_SECTORS,
    LEAD_IN_SECTORS,
    SessionStart,
    plan_disc,
)
from openaudiocopy.demo.writing import VirtualWriter


def project(tmp_path: Path, name: str, tracks: int = 2) -> OpenProject:
    paths = []
    for number in range(tracks):
        path = tmp_path / f"{name}-{number}.wav"
        wave_file(path, (300 + 75 * number) * 588, value=1000 + number)
        paths.append(path)
    return open_files(tuple(paths), CancellationToken())


def service_for(tmp_path: Path) -> tuple[WritingService, VirtualWriter]:
    backend = VirtualWriter(tmp_path / "recorder")
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    return service, backend


def write(
    service: WritingService,
    backend: VirtualWriter,
    opened: OpenProject,
    options: WriteOptions,
) -> WriteResult:
    token = CancellationToken()
    media = service.inspect(backend.recorder, token)
    return service.write(opened, media, options, token, lambda _: None)


def test_a_later_session_follows_the_lead_out_and_its_own_lead_in(
    tmp_path: Path,
) -> None:
    opened = project(tmp_path, "album")
    first = plan_disc(opened.project)
    assert first.tracks[0].start == -150 and first.tracks[0].index_one == 0

    lead_in = first.lead_out + FIRST_LEAD_OUT_SECTORS
    later = plan_disc(
        opened.project, SessionStart(lead_in + LEAD_IN_SECTORS, 3, number=2)
    )
    assert later.tracks[0].start == lead_in + LEAD_IN_SECTORS
    assert later.tracks[0].index_one == later.tracks[0].start + 150
    assert [track.number for track in later.tracks] == [3, 4]
    assert later.frames == first.frames
    assert later.session.lead_out_sectors == LATER_LEAD_OUT_SECTORS

    with pytest.raises(ValueError, match="track numbers end at 99"):
        plan_disc(opened.project, SessionStart(first_track=99))
    with pytest.raises(ValueError, match="first session starts"):
        SessionStart(program=1000, number=1)


def test_a_disc_left_open_takes_another_session_and_reads_back(
    tmp_path: Path,
) -> None:
    service, backend = service_for(tmp_path)

    first = write(
        service, backend, project(tmp_path, "one"), WriteOptions(leave_open=True)
    )
    assert first.written and first.verification_status == "Matched", first.error
    media = backend.media
    assert media.appendable and media.details.status == DiscStatus.OPEN_SESSION
    assert media.details.sessions == 1 and media.details.last_track == 2
    session = media.next_session()
    assert (session.number, session.first_track) == (2, 3)

    second = write(service, backend, project(tmp_path, "two", tracks=3), WriteOptions())
    assert second.written and second.verification_status == "Matched", second.error
    assert backend.media.details.status == DiscStatus.FINISHED

    layout = backend.load(backend.recorder.identifier, CancellationToken()).layout
    assert [session.number for session in layout.sessions] == [1, 2]
    assert [track.number for track in layout.tracks] == [1, 2, 3, 4, 5]
    assert layout.tracks[2].start == session.program + 150


def test_the_first_track_number_can_start_elsewhere(tmp_path: Path) -> None:
    service, backend = service_for(tmp_path)
    result = write(
        service, backend, project(tmp_path, "disc"), WriteOptions(first_track=7)
    )
    assert result.written and result.verification_status == "Matched", result.error
    layout = backend.load(backend.recorder.identifier, CancellationToken()).layout
    assert [track.number for track in layout.tracks] == [7, 8]


def test_a_closed_disc_takes_no_further_session(tmp_path: Path) -> None:
    service, backend = service_for(tmp_path)
    assert write(service, backend, project(tmp_path, "one"), WriteOptions()).written
    refused = write(service, backend, project(tmp_path, "two"), WriteOptions())
    assert not refused.written and "left open" in refused.error


def test_write_options_continue_an_open_disc(qtbot: QtBot, tmp_path: Path) -> None:
    window, backend = writer(qtbot, tmp_path)
    window.set_project(project(tmp_path, "one"))
    options = window.write_options

    window.write_layout.click()
    assert options.first_track.value() == 1 and options.close_mode.isEnabled()
    options.close_mode.setCurrentIndex(1)
    window.write.click()
    qtbot.waitUntil(lambda: not window.busy, timeout=15000)
    result = window.last_result
    assert result is not None and result.written, result and result.error
    window.write_progress.result_prompt.accept()

    window._media(backend.media)
    assert window.write.isEnabled()
    window.write_layout.click()
    assert options.first_track.value() == 3
    assert options.chosen_first_track() is None
    options.first_track.setValue(10)
    assert options.chosen_first_track() == 10
    options.reject()
