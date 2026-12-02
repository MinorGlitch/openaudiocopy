"""Identifier acquisition uses an exclusive session and preserves chosen metadata."""

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from support.outputs import image_drive

from openaudiocopy.application.disc_codes import prepare_disc_codes
from openaudiocopy.application.disc_metadata import MetadataStatus
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadSession,
)
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.output import CueMetadataSettings
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import ExtractionPlan, make_plan
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.outputs.cue import render_cue


class MetadataSession:
    def __init__(self, drive: MetadataDrive, audio: ReadSession) -> None:
        self.drive = drive
        self.audio = audio
        self.layout = audio.layout

    def read_cd_text(self, cancel: CancellationToken) -> bytes:
        raise AssertionError("CUE identifier retrieval must not read CD-Text")

    def read_catalog(self, cancel: CancellationToken) -> str | None:
        self.drive.calls.append("catalog")
        cancel.check()
        return self.drive.catalog

    def read_isrc(self, track_number: int, cancel: CancellationToken) -> str | None:
        self.drive.calls.append(track_number)
        cancel.check()
        if self.drive.error is not None:
            raise self.drive.error
        return self.drive.codes.get(track_number)

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        return self.audio.read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)


class MetadataDrive:
    def __init__(self) -> None:
        self.source = image_drive()
        self.info, self.layout = self.source.info, self.source.layout
        self.catalog: str | None = "1234567890123"
        self.codes = {1: "GBABC2600001", 2: "GBABC2600002"}
        self.calls: list[str | int] = []
        self.opens = 0
        self.closed = 0
        self.error: DeviceError | None = None

    @contextmanager
    def open(
        self, media_id: str, *, cancel: CancellationToken | None = None
    ) -> Generator[ReadSession]:
        self.opens += 1
        try:
            with self.source.open(media_id, cancel=cancel) as audio:
                yield MetadataSession(self, audio)
        finally:
            self.closed += 1


def planned(tmp_path: Path, drive: MetadataDrive) -> ExtractionPlan:
    return make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        create_cue=True,
        cue_metadata=CueMetadataSettings(read_codes=True),
        tags=AudioTags(values=(("COMMENT", "One"), ("COMMENT", "Two"))),
        track_tags={1: (("GENRE", "Jazz"), ("GENRE", "Fusion"))},
    )


def test_acquisition_reads_selected_tracks_and_enriches_cue(tmp_path: Path) -> None:
    drive = MetadataDrive()
    plan = planned(tmp_path, drive)
    result = prepare_disc_codes(plan, drive, CancellationToken())
    assert drive.calls == ["catalog", 1]
    assert drive.opens == drive.closed == 1
    assert result.notices == ()
    assert result.metadata is not None
    assert result.metadata.catalog.status == MetadataStatus.READ
    assert result.plan.tags.values == (
        ("COMMENT", "One"),
        ("COMMENT", "Two"),
        ("BARCODE", "1234567890123"),
    )
    assert result.plan.tracks[0].tags == (
        ("GENRE", "Jazz"),
        ("GENRE", "Fusion"),
        ("ISRC", "GBABC2600001"),
    )
    text = render_cue(result.plan.output.cue_sheets[0])
    assert "CATALOG 1234567890123\r\n" in text
    assert "    ISRC GBABC2600001\r\n" in text
    assert result.plan.output.files == plan.output.files
    assert result.plan.output_directory == plan.output_directory
    assert result.plan.total_work == plan.total_work
    assert plan.tags.values == (("COMMENT", "One"), ("COMMENT", "Two"))


@pytest.mark.parametrize("create_cue,read_codes", [(False, True), (True, False)])
def test_disabled_acquisition_does_not_open_drive(
    tmp_path: Path, create_cue: bool, read_codes: bool
) -> None:
    drive = MetadataDrive()
    plan = replace(
        planned(tmp_path, drive),
        create_cue=create_cue,
        cue_metadata=CueMetadataSettings(read_codes=read_codes),
    )
    result = prepare_disc_codes(plan, drive, CancellationToken())
    assert result.plan is plan and result.metadata is None
    assert drive.calls == [] and drive.opens == 0


def test_existing_identifiers_and_repeated_values_are_preserved(tmp_path: Path) -> None:
    drive = MetadataDrive()
    plan = planned(tmp_path, drive)
    plan = replace(
        plan,
        tags=replace(
            plan.tags, values=plan.tags.values + (("BARCODE", "2222222222222"),)
        ),
        tracks=(
            replace(
                plan.tracks[0], tags=plan.tracks[0].tags + (("ISRC", "USDEF2600020"),)
            ),
        ),
    )
    result = prepare_disc_codes(plan, drive, CancellationToken())
    assert result.plan.tags == plan.tags
    assert result.plan.tracks == plan.tracks
    assert len(result.notices) == 2
    assert all("existing value was retained" in notice for notice in result.notices)


@pytest.mark.parametrize(
    "error",
    [
        DeviceErrorCode.UNSUPPORTED,
        DeviceErrorCode.INVALID_RESPONSE,
        DeviceErrorCode.READ_FAILED,
    ],
)
def test_failed_isrc_keeps_catalog_and_reports_partial_result(
    tmp_path: Path, error: DeviceErrorCode
) -> None:
    drive = MetadataDrive()
    drive.error = DeviceError(error, "Unavailable identifier")
    result = prepare_disc_codes(planned(tmp_path, drive), drive, CancellationToken())
    assert ("BARCODE", "1234567890123") in result.plan.tags.values
    assert not any(k == "ISRC" for k, _ in result.plan.tracks[0].tags)
    assert len(result.notices) == 1 and "Track 01 ISRC" in result.notices[0]
    assert drive.opens == drive.closed == 1


def test_absent_identifiers_are_recorded_without_warning(tmp_path: Path) -> None:
    drive = MetadataDrive()
    drive.catalog = None
    drive.codes = {}
    result = prepare_disc_codes(planned(tmp_path, drive), drive, CancellationToken())
    assert result.notices == ()
    assert result.metadata is not None
    assert result.metadata.catalog.status == MetadataStatus.ABSENT
    assert result.metadata.isrcs[0][1].status == MetadataStatus.ABSENT


def test_media_change_and_cancellation_never_return_prepared_codes(
    tmp_path: Path,
) -> None:
    drive = MetadataDrive()
    drive.error = DeviceError(DeviceErrorCode.MEDIA_CHANGED, "Changed disc")
    plan = planned(tmp_path, drive)
    with pytest.raises(DeviceError, match="Changed disc"):
        prepare_disc_codes(plan, drive, CancellationToken())
    assert drive.opens == drive.closed == 1
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        prepare_disc_codes(plan, drive, cancel)
    assert drive.opens == 1


def test_plan_for_another_loaded_disc_is_rejected_before_open(tmp_path: Path) -> None:
    drive = MetadataDrive()
    plan = planned(tmp_path, drive)
    drive.layout = replace(drive.layout, media_id="different-disc")
    with pytest.raises(DeviceError, match="disc changed"):
        prepare_disc_codes(plan, drive, CancellationToken())
    assert drive.opens == 0


@pytest.mark.parametrize(
    "scenario,status",
    [
        (Scenario.CLEAN, MetadataStatus.READ),
        (Scenario.NO_DISC_METADATA, MetadataStatus.ABSENT),
        (Scenario.METADATA_UNSUPPORTED, MetadataStatus.UNSUPPORTED),
    ],
)
def test_virtual_drive_prepares_identifiers_without_network(
    tmp_path: Path, scenario: Scenario, status: MetadataStatus
) -> None:
    workspace = open_workspace(tmp_path / "workspace", album_by_key("quick"), scenario)
    token = CancellationToken()
    discovery = discover_drive_layout(workspace.drive, token)
    drive = workspace.drive.with_layout(discovery.layout)
    plan = make_plan(
        drive.info,
        drive.layout,
        [2, 3],
        {},
        tmp_path,
        create_cue=True,
        cue_metadata=CueMetadataSettings(read_codes=True),
    )

    prepared = prepare_disc_codes(plan, drive, token)
    assert prepared.metadata is not None
    assert prepared.metadata.catalog.status == status
    assert tuple(number for number, _ in prepared.metadata.isrcs) == (2, 3)
    assert all(item.status == status for _, item in prepared.metadata.isrcs)
    assert prepared.plan.output.files == plan.output.files

    text = render_cue(prepared.plan.output.cue_sheets[0])
    if status == MetadataStatus.READ:
        assert "CATALOG 5901234123457\r\n" in text
        assert "    ISRC GBABC2600002\r\n" in text
        assert "    ISRC GBABC2600003\r\n" in text
    else:
        assert "CATALOG " not in text and "ISRC " not in text
    assert bool(prepared.notices) == (status == MetadataStatus.UNSUPPORTED)
