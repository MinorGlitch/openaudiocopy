"""Map an extraction's immutable audio files to independent encoded outputs."""

from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import EncoderConfiguration, OutputPreset
from openaudiocopy.core.models.output import AudioFile, CueSheet, OutputMode
from openaudiocopy.core.models.processing import ProcessingResult
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.output_paths import encoded_destination
from openaudiocopy.outputs.cue import render_cue

from .adapter import adapter_for
from .artifacts import output_location
from .input import prepare_metadata
from .model import EncodingRequest, EncodingSnapshot, EncodingStatus, PcmArtifact
from .plan import EncodingPlan
from .queue import EncodingQueue
from .store import BatchRecord, CueDependency


class EncodingBatch:
    def __init__(
        self,
        plan: EncodingPlan,
        queue: EncodingQueue,
        cancel: CancellationToken,
        *,
        directory: Path | None = None,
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
                adapter.validate_metadata(prepare_metadata(plan.tags_for(file), preset))
            identity = adapter.resolve(preset, cancel)
            self.identities[preset.identifier] = identity
            configurations.append(
                EncoderConfiguration(
                    preset=preset.identifier,
                    executable=str(identity.executable),
                    version=identity.version,
                    options=adapter.audio_options(preset),
                )
            )
        self.configurations = tuple(configurations)
        self.identifiers: tuple[str, ...] = ()
        self.directory = directory if directory is not None else plan.output_directory
        self.artifacts = self.directory / plan.artifact_directory
        for file in plan.output.files:
            for preset in plan.encodings:
                destination = self._destination(file, preset)
                if destination.exists():
                    raise FileExistsError(f"Output already exists: {destination}")
        self.identifier = uuid4().hex
        cues = []
        if plan.output.mode in (OutputMode.TRACKS, OutputMode.INDICES):
            for preset in plan.encodings:
                for cue in plan.output.cue_sheets:
                    cues.append(
                        CueDependency(
                            destination=self.directory
                            / preset.identifier
                            / cue.filename,
                            content=render_cue(self._sheet(cue, preset.codec)),
                            required_outputs=tuple(
                                self._destination(file, preset)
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
                requires_replacement=requires_replacement,
                workspace=output_location(owned_workspace / ".anchor")
                if owned_workspace
                else None,
            )
        )

    def reserve(self, source: Path) -> Path:
        existing = self.queue.store.source(source)
        if existing is not None:
            if existing["batch_id"] != self.identifier:
                raise FileExistsError("Another batch owns this working audio")
            return source
        return self.queue.artifacts.reserve(source, self.identifier)

    def cleanup_unsubmitted(self) -> None:
        submitted = {
            s.request.artifact.path for s in self.queue.snapshots(self.identifiers)
        }
        for row in self.queue.store.sources():
            path = Path(row["path"])
            if row["batch_id"] == self.identifier and path not in submitted:
                self.queue.artifacts.discard(path)
        self.queue.producer_finished(self.identifier)

    def _sheet(self, sheet: CueSheet, extension: str) -> CueSheet:
        return replace(
            sheet,
            tracks=tuple(
                replace(
                    track,
                    indices=tuple(
                        replace(
                            index,
                            filename=str(
                                Path(index.filename).with_suffix("." + extension)
                            ),
                        )
                        for index in track.indices
                    ),
                )
                for track in sheet.tracks
            ),
        )

    def _destination(self, file: AudioFile, preset: OutputPreset) -> Path:
        return encoded_destination(
            self.directory,
            file.filename,
            self.plan.output.mode,
            preset,
            self.plan.encodings[0],
        )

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
        for preset in self.plan.encodings:
            companions = tuple(
                self._sheet(cue, preset.codec)
                for cue in self.plan.output.cue_sheets
                if self.plan.output.mode == OutputMode.IMAGE
                and cue.audio_filenames == (file.filename,)
            )
            requests.append(
                EncodingRequest(
                    artifact=PcmArtifact(source, digest, processing),
                    destination=self._destination(file, preset),
                    source_filename=file.filename,
                    preset=preset,
                    identity=self.identities[preset.identifier],
                    tags=self.plan.tags_for(file),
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
