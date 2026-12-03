"""Measure final decoded output, then tag it before its publication is journaled."""

import shutil
from dataclasses import replace
from pathlib import Path

from openaudiocopy.audiofiles.loudness import scan_file, tag_changes
from openaudiocopy.audiofiles.tagging.adapter import inspect_tags, prepare_tags
from openaudiocopy.audiofiles.tagging.writer import write_tagged
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.loudness.model import GainMode, Loudness, album_loudness
from openaudiocopy.outputs.cue import write_cue
from openaudiocopy.outputs.replacement import file_sha256

from .loudness_model import OutputLoudness
from .model import AudioFileInput, EncodingSnapshot, EncodingStatus
from .pcm_files import sync_file
from .publication import Publications
from .sources import validate_input


class OutputLoudnessJobs:
    def __init__(self, publications: Publications) -> None:
        self.publications = publications
        self.store = publications.store

    def scan(
        self, snapshot: EncodingSnapshot, staged: Path, cancel: CancellationToken
    ) -> None:
        measured = scan_file(staged, cancel)
        sync_file(staged)
        self.store.save_loudness(
            snapshot.identifier,
            OutputLoudness(staged, measured.sha256, measured.measurement),
        )

    def publish(
        self,
        snapshot: EncodingSnapshot,
        album: Loudness | None,
        cancel: CancellationToken,
    ) -> None:
        key = snapshot.identifier
        if isinstance(snapshot.request.source, AudioFileInput):
            validate_input(snapshot.request.source, cancel)
        if self.publications.prepared(key):
            self.publications.finish(key, cancel)
            return
        value = self.store.loudness(key)
        if value is None:
            raise ValueError("The output has no complete loudness scan")
        if file_sha256(value.staged, cancel) != value.sha256:
            raise ValueError("Encoded audio changed after loudness scanning")
        if value.tagged is None:
            original = inspect_tags(value.staged)
            prepared = prepare_tags(
                value.staged,
                value.staged,
                original,
                tag_changes(value.staged, value.track, album),
                snapshot.request.id3,
            )
            # Until recorded, this copy is disposable. Reuse one private directory
            # so an interrupted process cannot accumulate copies on later retries.
            working = value.staged.parent / "replaygain"
            if working.exists():
                shutil.rmtree(working)
            working.mkdir()
            target = working / value.staged.name
            try:
                write_tagged(
                    value.staged, original, value.sha256, prepared, target, cancel
                )
                sync_file(target)
                value = replace(
                    value,
                    album=album,
                    tagged=target,
                    tagged_sha256=file_sha256(target, cancel),
                )
                self.store.save_loudness(key, value)
            except BaseException:
                shutil.rmtree(working)
                raise
        if value.album != album:
            raise ValueError("Album membership changed after loudness scanning")
        assert value.tagged is not None
        if file_sha256(value.tagged, cancel) != value.tagged_sha256:
            raise ValueError("Tagged output changed before publication")

        pending = [(value.tagged, snapshot.request.destination)]
        for sheet in snapshot.request.companions:
            cue = value.staged.parent / sheet.filename
            write_cue(sheet, cue, cancel)
            pending.append((cue, snapshot.request.destination.parent / sheet.filename))
        self.publications.prepare(key, tuple(pending), cancel)
        self.publications.finish(key, cancel)

    def finish_albums(self, batch_id: str | None, cancel: CancellationToken) -> None:
        if batch_id is None:
            return
        batch = next(
            item for item in self.store.batches() if item.identifier == batch_id
        )
        members = tuple(
            item
            for item in self.store.tasks(include_hidden=True)
            if item.request.batch_id == batch_id
        )
        presets = {
            item.request.preset.identifier
            for item in members
            if item.request.preset.replay_gain == GainMode.ALBUM
        }
        for preset in presets:
            group = tuple(
                item for item in members if item.request.preset.identifier == preset
            )
            if {item.request.source_filename for item in group} != set(
                batch.expected_files
            ):
                continue
            if any(
                item.status
                not in (EncodingStatus.WAITING_ALBUM, EncodingStatus.COMPLETE)
                for item in group
            ):
                continue
            scans = tuple(self.store.loudness(item.identifier) for item in group)
            if any(value is None for value in scans):
                raise ValueError("An album member has no completed loudness scan")
            album = album_loudness(
                tuple(value.track for value in scans if value is not None)
            )
            for item in group:
                if isinstance(item.request.source, AudioFileInput):
                    validate_input(item.request.source, cancel)
            for item in group:
                cancel.check()
                if item.status == EncodingStatus.COMPLETE:
                    self.publications.validate_task(item, cancel)
                    continue
                self.publish(item, album, cancel)
                self.store.update(
                    replace(
                        item,
                        status=EncodingStatus.COMPLETE,
                        done_frames=item.request.source.digest.frames,
                        error="",
                        validation=self.store.validation(item.identifier),
                    )
                )
