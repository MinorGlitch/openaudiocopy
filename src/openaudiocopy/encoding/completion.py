"""Publish persisted companion files after their validated audio dependencies."""

import tempfile
from pathlib import Path
from threading import RLock

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.playlist import PlaylistEntry
from openaudiocopy.outputs.playlist import render_playlist
from openaudiocopy.outputs.replacement import ReplacementJournal

from .loudness import OutputLoudnessJobs
from .model import EncodingSnapshot, EncodingStatus
from .playlist import PlaylistDependency
from .publication import Publications
from .store import JobStore


class BatchCompletion:
    def __init__(self, store: JobStore, publications: Publications) -> None:
        self.store, self.publications = store, publications
        self.replacements = ReplacementJournal(store)
        self.loudness = OutputLoudnessJobs(publications)
        self._lock = RLock()

    def finish(
        self,
        cancel: CancellationToken,
        batch_id: str | None = None,
    ) -> tuple[Path, ...]:
        with self._lock:
            return self._finish(cancel, batch_id)

    def _finish(
        self, cancel: CancellationToken, batch_id: str | None
    ) -> tuple[Path, ...]:
        if batch_id is not None:
            replacement = self.store.publication("replace:" + batch_id)
            if replacement and replacement["complete"]:
                return self.paths(batch_id) + self.playlist_paths(batch_id)
        self.loudness.finish_albums(batch_id, cancel)
        snapshots = self.store.tasks(include_hidden=True)
        complete = {
            item.request.destination
            for item in snapshots
            if item.status == EncodingStatus.COMPLETE
        }
        paths = []
        for batch in self.store.batches():
            if batch_id != batch.identifier:
                continue
            for index, cue in enumerate(batch.cues):
                identifier = f"cue:{batch.identifier}:{index}"
                if not set(cue.required_outputs) <= complete:
                    continue
                for snapshot in snapshots:
                    if snapshot.request.destination in cue.required_outputs:
                        self.publications.validate_task(snapshot, cancel)
                paths.extend(
                    self._publish_text(
                        identifier, cue.destination, cue.content.encode("utf-8"), cancel
                    )
                )
            members = tuple(
                item for item in snapshots if item.request.batch_id == batch.identifier
            )
            for index, playlist in enumerate(batch.playlists):
                paths.extend(
                    self._playlist(
                        f"playlist:{batch.identifier}:{index}",
                        playlist,
                        members,
                        cancel,
                    )
                )
            files = {item.request.source_filename for item in members}
            if files == set(batch.expected_files) and all(
                item.status == EncodingStatus.COMPLETE for item in members
            ):
                for snapshot in members:
                    self.publications.validate_task(snapshot, cancel)
                self.replacements.finish(batch.identifier, cancel)
        return tuple(paths)

    def _publish_text(
        self,
        identifier: str,
        destination: Path,
        content: bytes,
        cancel: CancellationToken,
    ) -> tuple[Path, ...]:
        if not self.publications.prepared(identifier):
            destination.parent.mkdir(parents=True, exist_ok=True)
            work = Path(tempfile.mkdtemp(prefix=".companion-", dir=destination.parent))
            staged = work / destination.name
            try:
                staged.write_bytes(content)
                self.publications.prepare(identifier, ((staged, destination),), cancel)
            except BaseException:
                if not self.publications.prepared(identifier):
                    staged.unlink(missing_ok=True)
                    work.rmdir()
                raise
        return self.publications.finish(identifier, cancel)

    def _playlist(
        self,
        identifier: str,
        playlist: PlaylistDependency,
        snapshots: tuple[EncodingSnapshot, ...],
        cancel: CancellationToken,
    ) -> tuple[Path, ...]:
        completed = {
            (item.request.destination, item.request.source_filename): item
            for item in snapshots
            if item.status == EncodingStatus.COMPLETE
        }
        if any(
            (member.destination, member.source_filename) not in completed
            for member in playlist.members
        ):
            return ()

        entries = []
        for member in playlist.members:
            snapshot = completed[member.destination, member.source_filename]
            self.publications.validate_task(snapshot, cancel)
            entries.append(
                PlaylistEntry(
                    path=member.destination,
                    frames=snapshot.request.source.digest.frames,
                    title=member.title,
                )
            )
        content = render_playlist(
            tuple(entries),
            playlist.destination,
            extended=playlist.extended,
            encoding=playlist.encoding,
        )
        return self._publish_text(identifier, playlist.destination, content, cancel)

    def paths(self, batch_id: str) -> tuple[Path, ...]:
        paths = []
        for batch in self.store.batches():
            if batch.identifier != batch_id:
                continue
            for index, cue in enumerate(batch.cues):
                document = self.store.publication(f"cue:{batch_id}:{index}")
                if document is not None and document["complete"]:
                    paths.append(cue.destination)
        return tuple(paths)

    def playlist_paths(self, batch_id: str) -> tuple[Path, ...]:
        paths = []
        for batch in self.store.batches():
            if batch.identifier != batch_id:
                continue
            for index, playlist in enumerate(batch.playlists):
                document = self.store.publication(f"playlist:{batch_id}:{index}")
                if document is not None and document["complete"]:
                    paths.append(playlist.destination)
        return tuple(paths)
