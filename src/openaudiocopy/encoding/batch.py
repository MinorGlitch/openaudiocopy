"""Map an extraction's immutable audio files to independent encoded outputs."""

from pathlib import Path
from uuid import uuid4

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.encoding.extra_options import split_options
from openaudiocopy.core.models.emphasis import Emphasis, select_regions
from openaudiocopy.core.models.encoding import EncoderConfiguration, OutputPreset
from openaudiocopy.core.models.output import AudioFile, OutputMode
from openaudiocopy.core.models.processing import ProcessingResult
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.pcm.emphasis_tags import with_emphasis
from openaudiocopy.core.planning.emphasis import output_warnings
from openaudiocopy.core.planning.output_paths import (
    OutputSet,
    folder_sets,
    preset_set,
)
from openaudiocopy.outputs.cue import cue_bytes

from .adapter import adapter_for
from .cue_sheets import preset_cue_sheet
from .input import prepare_metadata
from .model import EncodingRequest, EncodingSnapshot, EncodingStatus, PcmInput
from .pcm_files import output_location
from .plan import EncodingPlan
from .playlist import PlaylistDependency, plan_playlist
from .queue import EncodingQueue
from .store import BatchRecord, CueDependency


class EncodingBatch:
    def __init__(
        self,
        plan: EncodingPlan,
        queue: EncodingQueue,
        cancel: CancellationToken,
        *,
        root: Path | None = None,
        deferred: bool = False,
        requires_replacement: bool = False,
        owned_workspace: Path | None = None,
    ) -> None:
        self.plan, self.queue = plan, queue
        self.deferred = deferred
        self.identities = {}
        configurations = []
        for preset in plan.encodings:
            cancel.check()
            adapter = adapter_for(preset)
            for file in plan.output.files:
                regions = plan.emphasis_for(file)
                if preset.deemphasis and (
                    not regions
                    or any(
                        r.status in (Emphasis.UNKNOWN, Emphasis.CONFLICT)
                        for r in regions
                    )
                ):
                    raise ValueError(
                        "Resolve pre-emphasis before exporting a corrected copy"
                    )
                adapter.validate_metadata(
                    prepare_metadata(plan.tags_for(file), preset, plan.id3)
                )
            identity = adapter.resolve(preset, cancel)
            self.identities[preset.identifier] = identity
            configurations.append(
                EncoderConfiguration(
                    preset=preset.identifier,
                    executable=str(identity.executable),
                    version=identity.version,
                    options=(
                        *adapter.audio_options(preset),
                        *split_options(preset.extra_options),
                    ),
                )
            )
        self.configurations = tuple(configurations)
        self.identifiers: tuple[str, ...] = ()
        # The base directory the output sets' folders are relative to.
        self.root = root if root is not None else plan.destination
        album_folder = plan.output_directory.relative_to(plan.destination)
        self.directory = self.root / album_folder
        self.pcm_directory = self.directory / plan.pcm_subdirectory
        for file in plan.output.files:
            for preset in plan.encodings:
                destination = self._destination(file, preset)
                if destination.exists():
                    raise FileExistsError(f"Output already exists: {destination}")
        self.identifier = uuid4().hex

        # Each folder has one CUE sheet and one playlist, for the first
        # preset whose files are there.
        companions = tuple(
            item for item in folder_sets(plan.output_sets) if item.preset is not None
        )
        self.playlists: tuple[PlaylistDependency, ...] = ()
        if plan.playlist.enabled:
            self.playlists = tuple(
                plan_playlist(plan, self.root, item) for item in companions
            )
        for playlist in self.playlists:
            if playlist.destination.exists() or playlist.destination.is_symlink():
                raise FileExistsError(f"Output already exists: {playlist.destination}")
        cues = []
        if plan.output.mode in (OutputMode.TRACKS, OutputMode.INDICES):
            for item in companions:
                assert item.preset is not None
                for cue in plan.output.cue_sheets:
                    cues.append(
                        CueDependency(
                            destination=item.directory(self.root) / cue.filename,
                            content=cue_bytes(preset_cue_sheet(cue, item.preset)),
                            required_outputs=tuple(
                                self._destination(file, item.preset)
                                for file in plan.output.files
                            ),
                        )
                    )
        queue.register_batch(
            BatchRecord(
                identifier=self.identifier,
                directory=self.directory,
                expected_files=tuple(file.filename for file in plan.output.files),
                cues=tuple(cues),
                playlists=self.playlists,
                requires_replacement=requires_replacement,
                workspace=output_location(owned_workspace / ".anchor")
                if owned_workspace
                else None,
            )
        )

    @property
    def playlist_destinations(self) -> tuple[Path, ...]:
        return tuple(playlist.destination for playlist in self.playlists)

    @property
    def playlist_paths(self) -> tuple[Path, ...]:
        return self.queue.completion.playlist_paths(self.identifier)

    def reserve(self, source: Path) -> Path:
        existing = self.queue.store.source(source)
        if existing is not None:
            if existing["batch_id"] != self.identifier:
                raise FileExistsError("Another batch owns this working audio")
            return source
        return self.queue.pcm_files.reserve(source, self.identifier)

    def cleanup_unsubmitted(self) -> None:
        submitted = {
            s.request.source.path for s in self.queue.snapshots(self.identifiers)
        }
        for row in self.queue.store.sources():
            path = Path(row["path"])
            if row["batch_id"] == self.identifier and path not in submitted:
                self.queue.pcm_files.discard(path)
        self.queue.producer_finished(self.identifier)

    def _output_set(self, preset: OutputPreset) -> OutputSet:
        return preset_set(self.plan.output_sets, preset.identifier)

    def _destination(self, file: AudioFile, preset: OutputPreset) -> Path:
        return self._output_set(preset).destination(self.root, file.filename)

    def submit(
        self,
        file: AudioFile,
        source: Path,
        digest: PcmDigest,
        cancel: CancellationToken,
        *,
        processing: ProcessingResult | None = None,
    ) -> None:
        requests = []
        regions = self.plan.emphasis_for(file)
        if processing is not None and processing.trim.frames != file.frames:
            regions = select_regions(
                regions,
                processing.trim.leading_frames,
                processing.trim.leading_frames + processing.trim.frames,
            )
        folders = folder_sets(self.plan.output_sets)
        for preset in self.plan.encodings:
            # Only a folder's first preset has a sheet; an image's is
            # published with the image.
            has_sheet = (
                bool(self.plan.output.cue_sheets)
                and self._output_set(preset) in folders
            )
            companions = tuple(
                preset_cue_sheet(cue, preset)
                for cue in self.plan.output.cue_sheets
                if self.plan.output.mode == OutputMode.IMAGE
                and has_sheet
                and cue.audio_filenames == (file.filename,)
            )
            requests.append(
                EncodingRequest(
                    source=PcmInput(source, digest, processing),
                    destination=self._destination(file, preset),
                    source_filename=file.filename,
                    preset=preset,
                    identity=self.identities[preset.identifier],
                    tags=with_emphasis(self.plan.tags_for(file), regions),
                    emphasis=regions,
                    command_fields=self.plan.command_fields_for(file),
                    id3=self.plan.id3,
                    crc_comment=self.plan.crc_comment,
                    disc_toc=self.plan.disc_toc,
                    encoder_credit=self.plan.encoder_credit,
                    metadata_warnings=output_warnings(
                        regions,
                        corrected=preset.deemphasis,
                        tags=preset.write_tags,
                        cue=has_sheet,
                    ),
                    track_numbers=tuple(s.track_number for s in file.spans),
                    companions=companions,
                    report_directory=self.directory,
                    private_report_paths=self.plan.private_report_paths,
                    batch_id=self.identifier,
                )
            )
        self.identifiers += self.queue.submit(
            tuple(requests), cancel, in_extraction=True, deferred=self.deferred
        )

    def finish(
        self, cancel: CancellationToken
    ) -> tuple[tuple[EncodingSnapshot, ...], tuple[Path, ...]]:
        self.queue.start_pending(self.identifiers)
        snapshots = self.queue.wait(self.identifiers, cancel)
        paths = [
            item.request.destination.parent / cue.filename
            for item in snapshots
            if item.status == EncodingStatus.COMPLETE
            for cue in item.request.companions
        ]
        paths.extend(self.queue.completion.paths(self.identifier))
        self.queue.finish_extraction(self.identifiers)
        self.queue.producer_finished(self.identifier)
        return snapshots, tuple(dict.fromkeys(paths))
