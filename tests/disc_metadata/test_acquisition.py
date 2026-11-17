"""Disc metadata uses ordinary sessions, with independent field outcomes."""

from pathlib import Path

import pytest

from openaudiocopy.application import disc_metadata
from openaudiocopy.application.disc_metadata import MetadataStatus, read_disc_metadata
from openaudiocopy.application.disc_metadata_provider import DiscMetadataProvider
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.demo.backend import DemoConnection
from openaudiocopy.demo.catalog import ALBUMS, Album, Scenario
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.resources import FetchMode


@pytest.mark.parametrize("album", ALBUMS, ids=lambda album: album.key)
def test_frozen_disc_text_and_codes_on_every_demo_album(
    tmp_path: Path, album: Album
) -> None:
    drive = open_workspace(tmp_path, album, Scenario.CLEAN).drive
    result = read_disc_metadata(drive, CancellationToken())
    assert result.text.status == result.catalog.status == MetadataStatus.READ
    assert result.text.value is not None and len(result.text.value) == 1
    fields = {(f.track, f.name): f.value for f in result.text.value[0].fields}
    assert fields[0, "TITLE"] == album.title
    assert fields[1, "TITLE"] == "First Light"
    assert result.catalog.value == "5901234123457"
    assert len(result.isrcs) == len(album.seconds)
    assert all(r.status == MetadataStatus.READ for _, r in result.isrcs)
    assert result.isrcs[-1][1].value == f"GBABC26{len(album.seconds):05d}"


@pytest.mark.parametrize(
    ("scenario", "text", "codes", "candidates"),
    [
        (Scenario.NO_DISC_METADATA, MetadataStatus.ABSENT, MetadataStatus.ABSENT, 0),
        (Scenario.INVALID_CD_TEXT, MetadataStatus.INVALID, MetadataStatus.READ, 1),
        (Scenario.MULTILINGUAL_CD_TEXT, MetadataStatus.READ, MetadataStatus.READ, 2),
        (
            Scenario.METADATA_UNSUPPORTED,
            MetadataStatus.UNSUPPORTED,
            MetadataStatus.UNSUPPORTED,
            0,
        ),
        (Scenario.METADATA_READ_ERROR, MetadataStatus.FAILED, MetadataStatus.FAILED, 0),
    ],
)
def test_optional_results_do_not_invent_absence_or_success(
    tmp_path: Path,
    scenario: Scenario,
    text: MetadataStatus,
    codes: MetadataStatus,
    candidates: int,
) -> None:
    drive = open_workspace(tmp_path, ALBUMS[1], scenario).drive
    result = read_disc_metadata(drive, CancellationToken())
    assert result.text.status == text
    assert result.catalog.status == codes
    lookup = DiscMetadataProvider(drive).lookup(
        drive.layout, CancellationToken(), mode=FetchMode.OFFLINE
    )
    assert len(lookup.candidates) == candidates
    if scenario == Scenario.MULTILINGUAL_CD_TEXT:
        assert {c.description.split(" · ")[0] for c in lookup.candidates} == {
            "English",
            "French",
        }
        assert {c.record.tracks[0].title for c in lookup.candidates} == {
            "First Light",
            "Lumière du matin",
        }


def test_conflicting_identifiers_are_not_proposed(tmp_path: Path) -> None:
    drive = open_workspace(tmp_path, ALBUMS[1], Scenario.CONFLICTING_CODES).drive
    lookup = DiscMetadataProvider(drive).lookup(
        drive.layout, CancellationToken(), mode=FetchMode.OFFLINE
    )
    assert len(lookup.candidates) == 1
    record = lookup.candidates[0].record
    assert not record.metadata.upc
    assert not any(k == "ISRC" for t in record.tracks for k, _ in t.tags)
    assert "omitted" in lookup.description
    assert record.metadata.title == ALBUMS[1].title


def test_transient_failure_retries_but_disc_change_aborts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = open_workspace(tmp_path, ALBUMS[1], Scenario.CLEAN).drive
    original = DemoConnection.read_catalog
    calls = []

    def transient(self: DemoConnection, cancel: CancellationToken) -> str | None:
        calls.append(1)
        if len(calls) < 3:
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Transient read failure")
        return original(self, cancel)

    monkeypatch.setattr(DemoConnection, "read_catalog", transient)
    result = read_disc_metadata(
        drive, CancellationToken(), text=False, track_numbers=(2,)
    )
    assert len(calls) == 3
    assert result.catalog.status == MetadataStatus.READ
    assert tuple(n for n, _ in result.isrcs) == (2,)

    def changed(self: DemoConnection, cancel: CancellationToken) -> str | None:
        raise DeviceError(DeviceErrorCode.MEDIA_CHANGED, "Disc changed")

    monkeypatch.setattr(DemoConnection, "read_catalog", changed)
    with pytest.raises(DeviceError) as failure:
        read_disc_metadata(drive, CancellationToken())
    assert failure.value.code == DeviceErrorCode.MEDIA_CHANGED
    monkeypatch.setattr(DemoConnection, "read_catalog", original)
    assert (
        read_disc_metadata(drive, CancellationToken()).catalog.status
        == MetadataStatus.READ
    )


def test_cancel_releases_the_session_without_returning_partial_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = open_workspace(tmp_path, ALBUMS[1], Scenario.CLEAN).drive
    original = DemoConnection.read_catalog
    token = CancellationToken()

    def cancelled(self: DemoConnection, cancel: CancellationToken) -> str | None:
        value = original(self, cancel)
        cancel.cancel()
        return value

    monkeypatch.setattr(DemoConnection, "read_catalog", cancelled)
    with pytest.raises(JobCancelled):
        read_disc_metadata(drive, token)
    monkeypatch.setattr(DemoConnection, "read_catalog", original)
    assert read_disc_metadata(drive, CancellationToken()).catalog.value


def test_slow_failed_field_stops_retrying_but_other_fields_are_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = open_workspace(tmp_path, ALBUMS[1], Scenario.CLEAN).drive
    now = [0.0]
    calls = []
    monkeypatch.setattr(disc_metadata, "monotonic", lambda: now[0])

    def slow_failure(self: DemoConnection, cancel: CancellationToken) -> str | None:
        calls.append(1)
        now[0] += 9
        raise DeviceError(DeviceErrorCode.READ_FAILED, "Identifier read failed")

    monkeypatch.setattr(DemoConnection, "read_catalog", slow_failure)
    result = read_disc_metadata(drive, CancellationToken(), text=False)

    assert calls == [1]
    assert result.catalog.status == MetadataStatus.TIMED_OUT
    assert result.catalog.value is None
    assert all(item.status == MetadataStatus.READ for _, item in result.isrcs)


def test_total_time_limit_preserves_results_and_marks_unread_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = open_workspace(tmp_path, ALBUMS[1], Scenario.CLEAN).drive
    original = DemoConnection.read_isrc
    now = [0.0]
    calls = []
    monkeypatch.setattr(disc_metadata, "monotonic", lambda: now[0])

    def slow_success(
        self: DemoConnection, number: int, cancel: CancellationToken
    ) -> str | None:
        calls.append(number)
        value = original(self, number, cancel)
        now[0] += 61
        return value

    monkeypatch.setattr(DemoConnection, "read_isrc", slow_success)
    result = read_disc_metadata(drive, CancellationToken())

    assert result.text.status == result.catalog.status == MetadataStatus.READ
    assert calls == [1]
    assert result.isrcs[0][1].status == MetadataStatus.READ
    assert result.isrcs[0][1].value is not None
    assert all(
        item.status == MetadataStatus.TIMED_OUT and item.value is None
        for _, item in result.isrcs[1:]
    )


def test_cancellation_takes_precedence_over_elapsed_read_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = open_workspace(tmp_path, ALBUMS[1], Scenario.CLEAN).drive
    now = [0.0]
    token = CancellationToken()
    monkeypatch.setattr(disc_metadata, "monotonic", lambda: now[0])

    def cancelled(self: DemoConnection, cancel: CancellationToken) -> str | None:
        now[0] += 61
        cancel.cancel()
        raise DeviceError(DeviceErrorCode.READ_FAILED, "Interrupted identifier read")

    monkeypatch.setattr(DemoConnection, "read_catalog", cancelled)
    with pytest.raises(JobCancelled):
        read_disc_metadata(drive, token, text=False)
