"""Execute one immutable request using a codec adapter and journaled publication."""

import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.outputs.cue import write_cue

from .adapter import adapter_for
from .artifacts import check_location
from .input import prepare_metadata
from .model import AudioFileInput, EncodingSnapshot
from .publication import Publications
from .sources import prepare_pcm, validate_input


class EncoderChanged(ValueError):
    pass


class AttemptRunner:
    def __init__(self, publications: Publications) -> None:
        self.publications = publications

    def run(
        self,
        snapshot: EncodingSnapshot,
        cancel: CancellationToken,
        change: Callable[[str, int], None],
    ) -> None:
        request = snapshot.request
        replacement = (
            self.publications.store.publication("replace:" + request.batch_id)
            if request.batch_id
            else None
        )
        if replacement and replacement["complete"]:
            self.publications.validate_task(snapshot, cancel)
            return
        check_location(request.output_location)
        if isinstance(request.artifact, AudioFileInput):
            validate_input(request.artifact, cancel)
        if not self.publications.prepared(snapshot.identifier):
            self.cleanup(snapshot.identifier)
        if self.publications.prepared(snapshot.identifier):
            self.publications.finish(snapshot.identifier, cancel)
            self.cleanup(snapshot.identifier)
            return

        self.publications.store.save_validation(snapshot.identifier, None)
        adapter = adapter_for(request.preset)
        identity = adapter.resolve(request.preset, cancel)
        if identity != request.identity:
            raise EncoderChanged(
                "The encoder changed since this task was prepared. "
                "Review it before resuming."
            )
        metadata = prepare_metadata(request.tags, request.preset)
        adapter.validate_metadata(metadata)
        # A missing mount must not be recreated as an ordinary directory.
        if not request.artifact.path.parent.is_dir():
            raise FileNotFoundError("Working audio volume is unavailable")
        request.destination.parent.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=".encode-", dir=request.destination.parent))
        self.publications.store.save_working(snapshot.identifier, work)
        try:
            source = prepare_pcm(request.artifact, work, cancel, change)
            staged = work / request.destination.name
            validation = adapter.encode(
                source,
                staged,
                request.artifact.digest,
                metadata,
                request.preset,
                identity,
                cancel,
                change,
            )
            self.publications.store.save_validation(snapshot.identifier, validation)
            pending = [(staged, request.destination)]
            for sheet in request.companions:
                cue = work / sheet.filename
                write_cue(sheet, cue, cancel)
                pending.append((cue, request.destination.parent / sheet.filename))
            if isinstance(request.artifact, AudioFileInput):
                validate_input(request.artifact, cancel)
            self.publications.prepare(snapshot.identifier, tuple(pending), cancel)
            self.publications.finish(snapshot.identifier, cancel)
            self.cleanup(snapshot.identifier)
        finally:
            # Once publication is prepared its evidence must survive a partial commit.
            if not self.publications.prepared(snapshot.identifier):
                self.cleanup(snapshot.identifier)

    def validate_cleanup(self, identifier: str) -> None:
        """Check the working directory before a discard changes any of its inputs."""
        working = self.publications.store.working(identifier)
        if working is None:
            return
        path, device, inode = working
        if not path.parent.is_dir():
            raise FileNotFoundError("Encoder working volume is unavailable")
        if path.exists() or path.is_symlink():
            stat = path.stat(follow_symlinks=False)
            if path.is_symlink() or (stat.st_dev, stat.st_ino) != (device, inode):
                raise ValueError("Encoder working directory was replaced")

    def cleanup(self, identifier: str) -> None:
        self.validate_cleanup(identifier)
        working = self.publications.store.working(identifier)
        if working is not None and working[0].exists():
            shutil.rmtree(working[0])
        self.publications.store.forget_working(identifier)
