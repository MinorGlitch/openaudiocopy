"""Immutable extraction choices and explicit output/verification ranges."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from uuid import uuid4

from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.disc import DiscLayout, DriveInfo, TrackKind
from openaudiocopy.core.models.drive_speed import SpeedSettings
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset, validate_presets
from openaudiocopy.core.models.id3 import (
    DEFAULT_COMMENT,
    DEFAULT_ID3,
    CommentSettings,
    Id3Settings,
)
from openaudiocopy.core.models.naming import (
    DEFAULT_NAMING,
    DEFAULT_NAMING_METADATA,
    NamingMetadata,
    NamingSettings,
)
from openaudiocopy.core.models.normalization import (
    DEFAULT_NORMALIZATION,
    NormalizationSettings,
)
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import (
    DEFAULT_CUE_METADATA,
    AlbumMetadata,
    CueEncoding,
    CueMetadataSettings,
    OutputLayout,
    OutputMode,
)
from openaudiocopy.core.models.playlist import DEFAULT_PLAYLIST, PlaylistSettings
from openaudiocopy.core.models.read_policy import ReadPolicy
from openaudiocopy.core.models.recovery import ReadMode, SecureSettings
from openaudiocopy.core.models.tags import TagValues
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFrameOffset,
    SampleRange,
    SectorCount,
)
from openaudiocopy.core.verification.accuraterip.disc import (
    verification_unavailable_reason,
)
from openaudiocopy.core.verification.ctdb.disc import disc_geometry

from .batches import output_batches
from .cue import cue_comment
from .data_boundary import data_boundary_warnings
from .filenames import output_filename as output_filename
from .naming import album_values, component, folder_parts, log_name, render
from .output import plan_output
from .output_paths import (
    OutputSet,
    folder_sets,
    plan_output_sets,
    playlist_filename,
    primary_set,
    refuse_collisions,
)
from .selection import planned_audio, selected_track_numbers, validate_range
from .track import PlannedTrack as PlannedTrack


@dataclass(frozen=True, slots=True)
class ExtractionSettings:
    read_sectors: SectorCount = SectorCount(64)
    read_offset_frames: SampleFrameOffset = SampleFrameOffset(0)
    gap_policy: GapPolicy = GapPolicy.PREVIOUS
    missing_samples: MissingSamples = MissingSamples.OMIT
    # EAC's "Synchronize between tracks": a track's first read is lined up
    # with the audio read last of the track before it, when that track ends
    # where this one begins. Without it, each track is placed on its own.
    sync_track_junctions: bool = True
    use_accuraterip: bool = True
    read_mode: ReadMode = ReadMode.SEQUENTIAL
    secure: SecureSettings = SecureSettings()
    offset_description: str = "Manual extraction setting"
    use_ctdb: bool = False
    allow_ctdb_repair: bool = False
    overread: bool = False
    speed: SpeedSettings = SpeedSettings()
    lock_tray: bool = True
    eject_when_read: bool = False
    policy: ReadPolicy = ReadPolicy()

    def uses_cache_bypass(
        self, drive: DriveInfo, operation: ExtractionOperation
    ) -> bool:
        if not drive.supports_cache_bypass:
            return False
        if self.read_mode.secure:
            return self.secure.bypass_cache
        # Separate Test/Copy observations should be independent when the adapter
        # can provide that guarantee, including in sequential reading mode.
        return operation != ExtractionOperation.COPY

    def __post_init__(self) -> None:
        if not isinstance(self.policy, ReadPolicy):
            raise ValueError("Expected typed extraction read policy")
        if not isinstance(self.read_mode, ReadMode) or not isinstance(
            self.secure, SecureSettings
        ):
            raise ValueError("Unknown reading strategy")

        if not 1 <= self.read_sectors <= 1024:
            raise ValueError("Read size must be between 1 and 1024 sectors")

        if type(self.read_offset_frames) is not int:
            raise ValueError("Read offset must use integer stereo sample frames")

        if type(self.use_accuraterip) is not bool:
            raise ValueError("AccurateRip selection must be boolean")
        if type(self.use_ctdb) is not bool:
            raise ValueError("CTDB selection must be boolean")
        if type(self.allow_ctdb_repair) is not bool:
            raise ValueError("CTDB repair selection must be boolean")
        if not isinstance(self.speed, SpeedSettings):
            raise ValueError("Expected typed drive-speed settings")
        if type(self.sync_track_junctions) is not bool:
            raise ValueError("Track synchronization selection must be boolean")
        if type(self.overread) is not bool:
            raise ValueError("Overreading selection must be boolean")
        if type(self.lock_tray) is not bool or type(self.eject_when_read) is not bool:
            raise ValueError("Tray settings must be boolean")

        if not isinstance(self.gap_policy, GapPolicy) or self.missing_samples not in (
            MissingSamples.PAD_SILENCE,
            MissingSamples.OMIT,
        ):
            raise ValueError("Unknown audio selection policy")


COVER_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/webp": ".webp",
}


@dataclass(frozen=True, slots=True)
class ExtractionPlan:
    job_id: str
    drive: DriveInfo
    layout: DiscLayout
    tracks: tuple[PlannedTrack, ...]
    destination: Path
    settings: ExtractionSettings
    accuraterip_file: Path | None = None
    output_mode: OutputMode = OutputMode.TRACKS
    create_cue: bool = False
    cue_metadata: CueMetadataSettings = DEFAULT_CUE_METADATA
    cue_encoding: CueEncoding = CueEncoding.UTF8
    album: AlbumMetadata = AlbumMetadata()
    encodings: tuple[OutputPreset, ...] = ()
    keep_wave: bool = False
    tags: AudioTags = AudioTags()
    encoding_workers: int = 1
    naming: NamingSettings = DEFAULT_NAMING
    naming_metadata: NamingMetadata = DEFAULT_NAMING_METADATA
    operation: ExtractionOperation = ExtractionOperation.COPY
    ctdb_file: Path | None = None
    selection: SampleRange | None = None
    range_name: str = "Range"
    catalog: CatalogSettings | None = None
    normalization: NormalizationSettings = NormalizationSettings()
    trim_silence: bool = False
    report_checksum: bool = True
    private_report_paths: bool = True
    write_report: bool = True
    report_frames: bool = False
    eac_log_compatibility: bool = False
    playlist: PlaylistSettings = PlaylistSettings()
    # How MP3 files are tagged, and the comment every output file gets.
    id3: Id3Settings = DEFAULT_ID3
    comment: CommentSettings = DEFAULT_COMMENT
    # EAC's "Write cover image into extraction folder": the naming scheme of
    # the cover file in the album folder, or empty for none.
    cover_name: str = ""
    output: OutputLayout = field(init=False)
    # The WAV files and each preset's files, with their folders.
    output_sets: tuple[OutputSet, ...] = field(init=False)
    _read_for_verification: bool = field(init=False, repr=False)
    _total_work: int = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.playlist, PlaylistSettings):
            raise ValueError("Expected typed playlist settings")
        if not isinstance(self.cue_metadata, CueMetadataSettings):
            raise ValueError("Expected typed CUE metadata settings")
        if not isinstance(self.cue_encoding, CueEncoding):
            raise ValueError("Unknown CUE text encoding")
        if type(self.eac_log_compatibility) is not bool:
            raise ValueError("EAC log compatibility selection must be boolean")
        if type(self.write_report) is not bool or type(self.report_frames) is not bool:
            raise ValueError("Report saving and time format must be boolean")
        if type(self.report_checksum) is not bool:
            raise ValueError("Report checksum selection must be boolean")
        if type(self.private_report_paths) is not bool:
            raise ValueError("Report path privacy selection must be boolean")
        if type(self.trim_silence) is not bool:
            raise ValueError("Silence trimming must be boolean")
        if not isinstance(self.normalization, NormalizationSettings):
            raise ValueError("Expected typed normalization settings")
        if not isinstance(self.operation, ExtractionOperation):
            raise ValueError("Unknown extraction operation")
        if not self.operation.writes_audio and (
            self.encodings or self.create_cue or self.keep_wave
        ):
            raise ValueError("Test-only reading cannot request audio outputs")
        validate_presets(self.encodings)
        if (
            type(self.keep_wave) is not bool
            or type(self.encoding_workers) is not int
            or not 1 <= self.encoding_workers <= 4
        ):
            raise ValueError("Invalid encoding job settings")
        if not re.fullmatch(r"[a-f0-9]{32}", self.job_id):
            raise ValueError("Job identifier must be a UUID hex value")

        if not self.tracks:
            raise ValueError("Select at least one audio track")

        if self.settings.read_mode.secure and not self.drive.supports_fresh_reads:
            raise ValueError(
                "Secure extraction needs confirmed cache handling for this drive. "
                "Run Detect Read Features in Drive Options and apply the results."
            )

        if (
            self.settings.read_mode.secure
            and self.drive.requires_cache_bypass
            and not self.settings.secure.bypass_cache
        ):
            raise ValueError(
                "Paranoid mode on this drive needs Disable CD-ROM drive cache"
                if self.settings.read_mode == ReadMode.PARANOID
                else "Secure extraction on this drive requires cache displacement"
            )

        if self.output_mode == OutputMode.CATALOG:
            if not isinstance(self.catalog, CatalogSettings):
                raise ValueError("Catalog extraction needs excerpt settings")
            if self.create_cue:
                raise ValueError(
                    "Catalog excerpts do not describe a complete CUE layout"
                )
        elif self.catalog is not None:
            raise ValueError("Catalog settings require catalog output")

        if self.output_mode == OutputMode.RANGE:
            if self.selection is None:
                raise ValueError("Range extraction needs a selected interval")
            validate_range(self.layout, self.selection)
            if tuple(t.source.number for t in self.tracks) != selected_track_numbers(
                self.layout, self.selection
            ):
                raise ValueError("Planned tracks do not cover the selected range")
        elif self.selection is not None:
            raise ValueError("Only range extraction accepts an explicit interval")
        if self.output_mode in (OutputMode.RANGE, OutputMode.INDICES):
            if self.create_cue:
                raise ValueError("CUE export requires a track or image arrangement")
            if self.settings.gap_policy != GapPolicy.NEXT:
                raise ValueError(
                    "Range and index selection use explicit pregap boundaries"
                )
        if (
            not isinstance(self.range_name, str)
            or not self.range_name.strip()
            or component(self.range_name) != self.range_name
        ):
            raise ValueError("A range filename must not be empty")

        numbers = tuple(track.source.number for track in self.tracks)
        if numbers != tuple(sorted(set(numbers))):
            raise ValueError("Planned tracks must be unique and in disc order")

        if any(track.source not in self.layout.tracks for track in self.tracks):
            raise ValueError("Planned track does not belong to the source layout")

        if any(
            track.audio
            != planned_audio(
                self.layout,
                track.source,
                self.settings.gap_policy,
                self.output_mode,
                self.selection,
                self.catalog,
            )
            for track in self.tracks
        ):
            raise ValueError("Planned audio does not match the layout and gap policy")

        if self.output_mode == OutputMode.IMAGE and (
            self.settings.gap_policy != GapPolicy.NEXT
            or set(numbers)
            != {t.number for t in self.layout.tracks if t.kind == TrackKind.AUDIO}
        ):
            raise ValueError(
                "Audio images preserve pregaps and include every audio track"
            )

        output = plan_output(
            self.layout,
            self.tracks,
            self.output_mode,
            self.create_cue,
            self.album,
            self.settings.gap_policy,
            self.naming,
            self.naming_metadata,
            self.range_name,
            self.catalog,
            self.normalization,
            self.effective_trim,
            cue_metadata=self.cue_metadata,
            album_tags=self.tags.values,
            cue_comment=cue_comment(eac_log_compatibility=self.eac_log_compatibility),
            cue_encoding=self.cue_encoding,
        )
        object.__setattr__(self, "output", output)
        output_batches(output)  # Reject any mapping that would reread a source track.
        if self.selection is not None and self.total_frames != self.selection.frames:
            raise ValueError("Output does not cover the entire selected range")
        if len({file.filename.casefold() for file in output.files}) != len(
            output.files
        ):
            raise ValueError("Output filenames must be unique")

        # Folder templates are rendered, and output paths compared, before any
        # read.
        object.__setattr__(
            self,
            "output_sets",
            plan_output_sets(
                self.encodings,
                keep_wave=self.keep_wave,
                album_folder=self.album_folder,
                render_folder=self._render_folder,
            ),
        )
        refuse_collisions(self.planned_files(), primary_set(self.output_sets))

        if not self.destination.is_absolute():
            raise ValueError("Destination must be an absolute directory path")

        if (
            self.accuraterip_file is not None
            and not self.accuraterip_file.is_absolute()
        ):
            raise ValueError("Offline AccurateRip response must have an absolute path")

        # Resolve disc eligibility once for this immutable plan. A replacement
        # plan runs validation again, so layout/settings changes cannot reuse it.
        object.__setattr__(
            self, "_read_for_verification", self._needs_verification_audio()
        )
        object.__setattr__(
            self, "_total_work", sum(self.track_work(track) for track in self.tracks)
        )

    @property
    def album_folder(self) -> tuple[str, ...]:
        """The album folder's names below the chosen folder.

        Without a folder template the files go straight into the chosen folder,
        as EAC writes them. A range always goes there.
        """
        if self.output_mode == OutputMode.RANGE:
            return ()
        return folder_parts(self.naming, self._album_values())

    def _album_values(self) -> dict[str, str]:
        return album_values(
            self.album,
            self.naming_metadata,
            sum(track.kind == TrackKind.AUDIO for track in self.layout.tracks),
        )

    def _render_folder(self, template: str) -> tuple[str, ...]:
        naming = replace(self.naming, folder=template)
        return folder_parts(naming, self._album_values())

    @property
    def output_directory(self) -> Path:
        """The album folder: the primary output set's, and the manifest's."""
        return self.destination.joinpath(*self.album_folder)

    def file_destinations(self, filename: str) -> tuple[Path, ...]:
        """Every output set's file for one planned WAV file."""
        return tuple(
            item.destination(self.destination, filename) for item in self.output_sets
        )

    def planned_files(self) -> tuple[tuple[OutputSet, PurePosixPath], ...]:
        """Each audio file, CUE sheet and playlist the plan writes, by set.

        Paths are relative to the chosen folder. Only the first reported set
        of a folder writes its CUE sheet and playlist.
        """
        if not self.operation.writes_audio:
            return ()
        files = [
            (item, item.relative(item.filename(file.filename)))
            for item in self.output_sets
            for file in self.output.files
        ]
        for item in folder_sets(self.output_sets):
            files.extend(
                (item, item.relative(cue.filename)) for cue in self.output.cue_sheets
            )
            if self.playlist.enabled:
                name = playlist_filename(
                    self.output_mode,
                    self.output.files[0].filename,
                    self.album.title,
                    self.playlist.extension,
                )
                files.append((item, item.relative(name)))
        return tuple(files)

    def planned_outputs(self) -> tuple[tuple[PurePosixPath, tuple[int, ...]], ...]:
        """Each file the plan writes, below the chosen folder, with its tracks.

        A CUE sheet or playlist holds no track of its own.
        """
        tracks = {
            item.relative(item.filename(file.filename)): tuple(
                span.track_number for span in file.spans
            )
            for item in self.output_sets
            for file in self.output.files
        }
        return tuple((path, tracks.get(path, ())) for _, path in self.planned_files())

    def cover_filename(self, media_type: str) -> str | None:
        """The cover image's file name in the album folder, if one is written."""
        if not self.cover_name or self.output_mode == OutputMode.RANGE:
            return None
        extension = COVER_EXTENSIONS.get(media_type)
        if extension is None:
            return None
        return render(self.cover_name, self._album_values(), self.naming) + extension

    @property
    def report_name(self) -> str:
        """Name the log and manifest as EAC names its log.

        The name is fixed, not taken from the naming templates: the album's
        artist and title for tracks, and the audio file's own name for an
        image or a range.
        """
        if self.output_mode == OutputMode.RANGE:
            return self.range_name
        if self.output_mode == OutputMode.IMAGE and self.output.files:
            return Path(self.output.files[0].filename).stem

        return log_name(
            self.album.performer,
            self.album.title,
            replace_spaces=self.naming.replace_spaces,
            replacements=self.naming.replacements,
        )

    @property
    def log_filename(self) -> str:
        return f"{self.report_name}.log"

    @property
    def manifest_filename(self) -> str:
        return f"{self.report_name}.json"

    @property
    def repair_filename(self) -> str:
        return (
            f"{self.range_name}.repair.json"
            if self.output_mode == OutputMode.RANGE
            else "repair.json"
        )

    @property
    def pcm_subdirectory(self) -> str:
        return (
            f".audio-{self.job_id}"
            if self.output_mode == OutputMode.RANGE
            else ".audio"
        )

    @property
    def total_frames(self) -> SampleFrameCount:
        return SampleFrameCount(sum(track.frames for track in self.tracks))

    def verifies_track(self, track: PlannedTrack) -> bool:
        return self.output_mode not in (OutputMode.RANGE, OutputMode.CATALOG) or (
            track.audio.output.start <= track.audio.verification.start
            and track.audio.verification.end <= track.audio.output.end
        )

    @property
    def complete_program(self) -> bool:
        return tuple(t.source.number for t in self.tracks) == tuple(
            t.number for t in self.layout.tracks if t.kind == TrackKind.AUDIO
        ) and all(self.verifies_track(t) for t in self.tracks)

    def _needs_verification_audio(self) -> bool:
        if self.output_mode in (OutputMode.RANGE, OutputMode.CATALOG):
            return False
        needs_verification = self.settings.use_accuraterip and (
            verification_unavailable_reason(self.layout) is None
        )
        if self.settings.use_ctdb and tuple(
            t.source.number for t in self.tracks
        ) == tuple(t.number for t in self.layout.tracks if t.kind == TrackKind.AUDIO):
            try:
                disc_geometry(self.layout)
            except ValueError:
                pass
            else:
                needs_verification = True
        return needs_verification

    def read_range(self, track: PlannedTrack) -> SampleRange:
        if not self._read_for_verification:
            return track.audio.output

        return SampleRange(
            min(track.audio.output.start, track.audio.verification.start),
            max(track.audio.output.end, track.audio.verification.end),
        )

    @property
    def effective_trim(self) -> bool:
        return self.trim_silence and not (
            self.create_cue or self.output_mode == OutputMode.IMAGE
        )

    @property
    def effective_missing_samples(self) -> MissingSamples:
        """Missing offset samples are always filled for a CUE sheet or image.

        A CUE index is a position in its file. Leaving samples out of the start
        of a file would move every later index by the read offset.
        """
        if self.create_cue or self.output_mode == OutputMode.IMAGE:
            return MissingSamples.PAD_SILENCE
        return self.settings.missing_samples

    @property
    def processing_warnings(self) -> tuple[str, ...]:
        from .emphasis import disc_regions, output_warnings

        warnings = []
        if self.trim_silence and not self.effective_trim:
            warnings.append(
                "Silence trimming is disabled for CUE output to preserve disc indices.",
            )
        padded = self.settings.missing_samples != self.effective_missing_samples
        if padded and self.operation.writes_audio:
            warnings.append(
                "Missing offset samples are filled with silence for CUE output "
                "to preserve disc indices.",
            )
        warnings.extend(data_boundary_warnings(self.layout, self.tracks))
        if self.operation.writes_audio and (not self.encodings or self.keep_wave):
            warnings.extend(
                output_warnings(
                    disc_regions(self.layout),
                    corrected=False,
                    tags=False,
                    # Kept WAV files share no sheet: it names the preset's.
                    cue=self.create_cue and not self.encodings,
                )
            )
        return tuple(warnings)

    def track_work(self, track: PlannedTrack) -> int:
        wave_work = 0
        if self.operation.writes_audio and (not self.encodings or self.keep_wave):
            wave_work = 2 * track.frames
        processing_work = (
            track.frames if self.normalization.enabled or self.effective_trim else 0
        )
        return (
            len(self.operation.passes)
            * (self.read_range(track).frames + processing_work)
            + wave_work
        )

    @property
    def total_work(self) -> int:
        return self._total_work


def make_plan(
    drive: DriveInfo,
    layout: DiscLayout,
    selected: Sequence[int],
    titles: Mapping[int, str],
    destination: Path,
    settings: ExtractionSettings | None = None,
    *,
    accuraterip_file: Path | None = None,
    ctdb_file: Path | None = None,
    output_mode: OutputMode = OutputMode.TRACKS,
    create_cue: bool = False,
    cue_metadata: CueMetadataSettings = DEFAULT_CUE_METADATA,
    cue_encoding: CueEncoding = CueEncoding.UTF8,
    album: AlbumMetadata | None = None,
    performers: Mapping[int, str] | None = None,
    composers: Mapping[int, str] | None = None,
    encodings: tuple[OutputPreset, ...] = (),
    keep_wave: bool = False,
    tags: AudioTags | None = None,
    encoding_workers: int = 1,
    naming: NamingSettings = DEFAULT_NAMING,
    naming_metadata: NamingMetadata = DEFAULT_NAMING_METADATA,
    track_tags: Mapping[int, TagValues] | None = None,
    operation: ExtractionOperation = ExtractionOperation.COPY,
    selection: SampleRange | None = None,
    range_name: str = "Range",
    catalog: CatalogSettings | None = None,
    normalization: NormalizationSettings = DEFAULT_NORMALIZATION,
    trim_silence: bool = False,
    report_checksum: bool = True,
    private_report_paths: bool = True,
    write_report: bool = True,
    report_frames: bool = False,
    eac_log_compatibility: bool = False,
    playlist: PlaylistSettings = DEFAULT_PLAYLIST,
    id3: Id3Settings = DEFAULT_ID3,
    comment: CommentSettings = DEFAULT_COMMENT,
    cover_name: str = "",
) -> ExtractionPlan:
    if output_mode == OutputMode.RANGE:
        if selection is None:
            raise ValueError("Range extraction needs a selected interval")
        selected = selected_track_numbers(layout, selection)
    requested = set(selected)
    if len(requested) != len(selected):
        raise ValueError("Selected track numbers must be unique")

    if not requested.issubset({track.number for track in layout.tracks}):
        raise ValueError("Selected track is absent from the disc")

    effective_settings = settings if settings is not None else ExtractionSettings()
    if output_mode in (OutputMode.IMAGE, OutputMode.RANGE, OutputMode.INDICES):
        effective_settings = replace(effective_settings, gap_policy=GapPolicy.NEXT)
    tracks = tuple(
        PlannedTrack(
            source=track,
            title=titles.get(track.number, f"Track {track.number:02d}"),
            audio=planned_audio(
                layout,
                track,
                effective_settings.gap_policy,
                output_mode,
                selection,
                catalog,
            ),
            performer=(performers or {}).get(track.number, ""),
            composer=(composers or {}).get(track.number, ""),
            tags=(track_tags or {}).get(track.number, ()),
        )
        for track in layout.tracks
        if track.number in requested
    )
    return ExtractionPlan(
        job_id=uuid4().hex,
        selection=selection,
        range_name=range_name,
        catalog=catalog,
        normalization=normalization,
        trim_silence=trim_silence,
        report_checksum=report_checksum,
        private_report_paths=private_report_paths,
        write_report=write_report,
        report_frames=report_frames,
        eac_log_compatibility=eac_log_compatibility,
        playlist=playlist,
        id3=id3,
        comment=comment,
        cover_name=cover_name,
        operation=operation,
        ctdb_file=ctdb_file.expanduser().resolve() if ctdb_file is not None else None,
        drive=drive,
        layout=layout,
        tracks=tracks,
        destination=destination.expanduser().resolve(),
        settings=effective_settings,
        accuraterip_file=accuraterip_file.expanduser().resolve()
        if accuraterip_file is not None
        else None,
        output_mode=output_mode,
        create_cue=create_cue,
        cue_metadata=cue_metadata,
        cue_encoding=cue_encoding,
        album=album or AlbumMetadata(),
        encodings=tuple(p for p in encodings if p.enabled),
        keep_wave=keep_wave,
        tags=tags if tags is not None else AudioTags(),
        encoding_workers=encoding_workers,
        naming=naming,
        naming_metadata=naming_metadata,
    )
