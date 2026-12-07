"""Rips of the virtual workspace's discs, through the application's own catalog.

Reference logs are rendered from these results with the run's timestamps and
read durations fixed, so that a frozen log does not depend on the clock.
"""

from dataclasses import dataclass, replace
from pathlib import Path

from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.naming import DEFAULT_NAMING, NamingSettings
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import AlbumMetadata, OutputMode
from openaudiocopy.core.models.playlist import DEFAULT_PLAYLIST, PlaylistSettings
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import (
    SampleRange,
    SectorAddress,
    sector_position,
)
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.demo.catalog import Album, Scenario, album_by_key
from openaudiocopy.demo.workspace import DemoWorkspace, open_workspace
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from support.extraction_jobs import run_extraction

# A fixed completion time and read duration for frozen reference logs.
REFERENCE_TIME = "2026-12-01T09:05:00+00:00"
REFERENCE_READ_SECONDS = 2.0


@dataclass(frozen=True)
class VirtualRip:
    workspace: DemoWorkspace
    plan: ExtractionPlan
    result: JobResult


def virtual_rip(
    root: Path,
    album: Album,
    scenario: Scenario,
    *,
    read_mode: ReadMode = ReadMode.SECURE,
    operation: ExtractionOperation = ExtractionOperation.COPY,
    output_mode: OutputMode = OutputMode.TRACKS,
    tracks: tuple[int, ...] | None = None,
    selection: SampleRange | None = None,
    encodings: tuple[OutputPreset, ...] = (),
    keep_wave: bool = False,
    create_cue: bool = False,
    playlist: PlaylistSettings = DEFAULT_PLAYLIST,
    naming: NamingSettings = DEFAULT_NAMING,
    eac_log_compatibility: bool = False,
    use_c2: bool | None = None,
) -> VirtualRip:
    """Rip with the workspace's own drive configuration and closed services.

    `use_c2` overrides the drive configuration's C2 setting.
    """
    workspace = open_workspace(root / "workspace", album, scenario)
    token = CancellationToken()
    layout = discover_drive_layout(workspace.drive, token).layout
    drive = workspace.drive.with_layout(layout)
    assert drive.secure_settings is not None

    output = root / "output"
    output.mkdir(exist_ok=True)
    # Images, ranges and indices keep each pregap with its own track.
    gap_policy = GapPolicy.PREVIOUS
    if output_mode != OutputMode.TRACKS:
        gap_policy = GapPolicy.NEXT
    secure = drive.secure_settings
    if use_c2 is not None:
        secure = replace(secure, use_c2=use_c2)
    settings = ExtractionSettings(
        read_mode=read_mode,
        secure=secure,
        gap_policy=gap_policy,
        use_accuraterip=True,
        use_ctdb=operation.writes_audio,
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        list(tracks or (track.number for track in album.layout.tracks)),
        {},
        output,
        settings,
        album=AlbumMetadata(title=album.title, performer="The Example Ensemble"),
        output_mode=output_mode,
        operation=operation,
        selection=selection,
        encodings=encodings,
        keep_wave=keep_wave,
        create_cue=create_cue,
        playlist=playlist,
        naming=naming,
        eac_log_compatibility=eac_log_compatibility,
    )
    result = run_extraction(
        plan,
        drive,
        token,
        provider=AccurateRipProvider(workspace.resources),
        mode=FetchMode.OFFLINE,
        ctdb_provider=CTDBProvider(workspace.resources),
    )
    return VirtualRip(workspace, plan, result)


# The version the frozen logs name in their header.
REFERENCE_VERSION = "0.1.0"


def frozen_clock(result: JobResult) -> JobResult:
    """Fix the run's timestamps, read durations and the program version.

    Every other fact is kept. The version is fixed so that a new release does
    not change the frozen logs.
    """
    assert result.details is not None
    return replace(
        result,
        details=replace(
            result.details,
            version=REFERENCE_VERSION,
            started_at=REFERENCE_TIME,
            finished_at=REFERENCE_TIME,
        ),
        file_passes=tuple(
            replace(
                item,
                measurements=replace(
                    item.measurements,
                    read_seconds=REFERENCE_READ_SECONDS,
                    processing_seconds=0.0,
                ),
            )
            for item in result.file_passes
        ),
    )


@dataclass(frozen=True)
class ReferenceCase:
    """A rip whose log is frozen as a reference for one of EAC's report arms."""

    scenario: Scenario
    read_mode: ReadMode = ReadMode.SECURE
    operation: ExtractionOperation = ExtractionOperation.COPY
    output_mode: OutputMode = OutputMode.TRACKS
    selection: SampleRange | None = None

    def rip(self, root: Path) -> VirtualRip:
        return virtual_rip(
            root,
            album_by_key("quick"),
            self.scenario,
            read_mode=self.read_mode,
            operation=self.operation,
            output_mode=self.output_mode,
            selection=self.selection,
        )


# From 300 sectors into the second track to 300 sectors into the fourth.
REFERENCE_RANGE = SampleRange(
    sector_position(SectorAddress(1500)), sector_position(SectorAddress(3750))
)

REFERENCE_CASES = {
    "tracks-timing-problem": ReferenceCase(
        Scenario.LOST_POSITION, operation=ExtractionOperation.TEST_COPY
    ),
    "tracks-burst-test": ReferenceCase(
        Scenario.CLEAN,
        read_mode=ReadMode.SEQUENTIAL,
        operation=ExtractionOperation.TEST,
    ),
    "range-copy": ReferenceCase(
        Scenario.CLEAN, output_mode=OutputMode.RANGE, selection=REFERENCE_RANGE
    ),
    "image-accuraterip-mismatch": ReferenceCase(
        Scenario.ACCURATERIP_MISMATCH,
        operation=ExtractionOperation.TEST_COPY,
        output_mode=OutputMode.IMAGE,
    ),
    "index-unconfirmed": ReferenceCase(
        Scenario.ACCURATERIP_UNCONFIRMED, output_mode=OutputMode.INDICES
    ),
}
