"""Execute one immutable request using a codec adapter and journaled publication."""

import shutil
import tempfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.core.loudness.tags import remove_gain
from openaudiocopy.core.models.tags import edit_tag_fields
from openaudiocopy.outputs.cue import write_cue

from .adapter import adapter_for
from .command import command_fields
from .emphasis import output_tags, render_correction
from .input import prepare_metadata
from .loudness import OutputLoudnessJobs
from .model import AudioFileInput, EncodingSnapshot, EncodingStatus, PcmInput
from .pcm_files import check_location
from .publication import Publications
from .sources import prepare_pcm, validate_input


class EncoderChanged(ValueError):
    pass


class AttemptRunner:
    def __init__(self, publications: Publications) -> None:
        self.publications = publications
        self.loudness = OutputLoudnessJobs(publications)

    def run(
        self,
        snapshot: EncodingSnapshot,
        cancel: CancellationToken,
        change: Callable[[str, int], None],
    ) -> bool:
        request = snapshot.request
        replacement = (
            self.publications.store.publication("replace:" + request.batch_id)
            if request.batch_id
            else None
        )
        if replacement and replacement["complete"]:
            self.publications.validate_task(snapshot, cancel)
            return True
        check_location(request.output_location)
        if isinstance(request.source, AudioFileInput):
            validate_input(request.source, cancel)
        if self.publications.prepared(snapshot.identifier):
            self.publications.finish(snapshot.identifier, cancel)
            self.cleanup(snapshot.identifier)
            return True
        if self.publications.store.loudness(snapshot.identifier) is not None:
            self.validate_cleanup(snapshot.identifier)
            if request.preset.replay_gain == GainMode.ALBUM:
                return False
            self.loudness.publish(snapshot, None, cancel)
            self.cleanup(snapshot.identifier)
            return True
        if not self.publications.prepared(snapshot.identifier):
            self.cleanup(snapshot.identifier)

        self.publications.store.save_validation(snapshot.identifier, None)
        adapter = adapter_for(request.preset)
        identity = adapter.resolve(request.preset, cancel)
        if identity != request.identity:
            raise EncoderChanged(
                "The encoder changed since this task was prepared. "
                "Review it before resuming."
            )
        tags = output_tags(request)
        if isinstance(request.source, PcmInput) or not request.preset.lossless:
            tags = remove_gain(tags)
        if request.crc_comment and isinstance(request.source, PcmInput):
            # EAC's CRC comment: the copied track's CRC.
            crc = request.source.digest.crc32.upper()
            tags = replace(
                tags,
                values=edit_tag_fields(tags.values, {"COMMENT": f"CRC : {crc}"}),
            )
        metadata = replace(
            prepare_metadata(tags, request.preset, request.id3),
            command_fields=command_fields(request),
            disc_toc=request.disc_toc,
            encoder_credit=request.encoder_credit,
        )
        adapter.validate_metadata(metadata)
        # A missing mount must not be recreated as an ordinary directory.
        if not request.source.path.parent.is_dir():
            raise FileNotFoundError("Working audio volume is unavailable")
        request.destination.parent.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=".encode-", dir=request.destination.parent))
        self.publications.store.save_working(snapshot.identifier, work)
        try:
            source = prepare_pcm(request.source, work, cancel, change)
            source, expected, corrected = render_correction(
                source, request, work, cancel, change
            )
            staged = work / request.destination.name
            validation = adapter.encode(
                source,
                staged,
                expected,
                metadata,
                request.preset,
                identity,
                cancel,
                change,
            )
            # A command-line encoder's file is not decoded, so it has none.
            if corrected and validation is not None:
                validation = replace(validation, deemphasis_applied=True)
            self.publications.store.save_validation(snapshot.identifier, validation)
            if request.preset.replay_gain != GainMode.OFF:
                change(EncodingStatus.SCANNING, 0)
                self.loudness.scan(snapshot, staged, cancel)
                if request.preset.replay_gain == GainMode.ALBUM:
                    if request.batch_id is None:
                        raise ValueError(
                            "Album scanning requires an explicit output batch"
                        )
                    return False
                self.loudness.publish(snapshot, None, cancel)
                self.cleanup(snapshot.identifier)
                return True
            pending = [(staged, request.destination)]
            for sheet in request.companions:
                cue = work / sheet.filename
                write_cue(sheet, cue, cancel)
                pending.append((cue, request.destination.parent / sheet.filename))
            if isinstance(request.source, AudioFileInput):
                validate_input(request.source, cancel)
            self.publications.prepare(snapshot.identifier, tuple(pending), cancel)
            self.publications.finish(snapshot.identifier, cancel)
            self.cleanup(snapshot.identifier)
            return True
        finally:
            # Prepared file records must survive a partially completed publication.
            if (
                not self.publications.prepared(snapshot.identifier)
                and self.publications.store.loudness(snapshot.identifier) is None
            ):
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
