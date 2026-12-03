"""Decode once for editing; save through the shared checked codec adapters."""

import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.audio import AudioSnapshot
from openaudiocopy.core.loudness.tags import remove_gain
from openaudiocopy.core.models.codec import CodecValidation
from openaudiocopy.core.models.encoding import (
    AlacSettings,
    AudioTags,
    OutputPreset,
    WaveSettings,
)
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.core.pcm.emphasis_tags import (
    EMPHASIS_FIELDS,
    regions_from_tags,
    with_emphasis,
)
from openaudiocopy.encoding.adapter import adapter_for
from openaudiocopy.encoding.input import prepare_metadata
from openaudiocopy.outputs.replacement import (
    Replacement,
    RollbackError,
    file_sha256,
    replace_outputs,
)

from .document import AudioDocument
from .storage import DEFAULT_WORKING_BYTES, PcmStorage

Progress = Callable[[str, int, int], None]


def open_document(
    path: Path,
    cancel: CancellationToken,
    progress: Progress | None = None,
    *,
    working_directory: Path | None = None,
    maximum_bytes: int = DEFAULT_WORKING_BYTES,
) -> AudioDocument:
    source = FileSource.inspect(path, cancel)
    digest = file_sha256(source.path, cancel)
    metadata = read_file_metadata(source.path)
    source.check_identity()
    storage = PcmStorage(working_directory, maximum_bytes)
    region = SampleRange(SampleFramePosition(0), SampleFramePosition(source.frames))

    def produce(consume: Callable[[bytes], None]) -> None:
        done = 0

        def accept(block: bytes) -> None:
            nonlocal done
            consume(block)
            done += len(block) // 4
            if progress:
                progress("Opening audio", done, source.frames)

        source.stream((region,), cancel, accept)

    audio = storage.append_stream(produce, source.frames, cancel)
    if any(key.upper() in EMPHASIS_FIELDS for key, _ in metadata.tags.values):
        audio = replace(audio, emphasis=regions_from_tags(metadata.tags, audio.frames))
    source.check_identity()
    return AudioDocument(
        storage,
        audio,
        metadata,
        path=source.path,
        source_sha256=digest,
    )


@dataclass(frozen=True, slots=True)
class SavedAudio:
    path: Path
    sha256: str
    validation: CodecValidation
    warnings: tuple[str, ...]
    cleanup_warning: str = ""


def output_preset(path: Path) -> OutputPreset:
    if path.suffix.lower() == ".flac":
        return OutputPreset()
    if path.suffix.lower() == ".m4a":
        return OutputPreset(identifier="alac", name="ALAC", settings=AlacSettings())
    if path.suffix.lower() in (".wav", ".wave"):
        return OutputPreset(
            identifier="wav",
            name="WAV",
            settings=WaveSettings(),
            write_tags=False,
            embed_cover=False,
        )
    raise ValueError("Save edited audio as WAV, FLAC or ALAC")


def export_warnings(tags: AudioTags, destination: Path) -> tuple[str, ...]:
    preset = output_preset(destination)
    if isinstance(preset.settings, WaveSettings) and (tags.values or tags.pictures):
        return (
            "WAV will not retain tags or artwork. Choose FLAC or ALAC to keep them.",
        )
    return ()


def save_audio(
    audio: AudioSnapshot,
    tags: AudioTags,
    destination: Path,
    expected_sha256: str | None,
    cancel: CancellationToken,
    progress: Progress | None = None,
) -> SavedAudio:
    if not audio.frames:
        raise ValueError("There is no audio to save")

    destination = destination.absolute()
    preset = output_preset(destination)
    # The snapshot owns emphasis after edits, even when no indications remain.
    # Original file tags must not restore flags for audio that was removed.
    tags = replace(
        tags,
        values=tuple(
            pair for pair in tags.values if pair[0].upper() not in EMPHASIS_FIELDS
        ),
    )
    tags = with_emphasis(tags, audio.emphasis)
    warnings = export_warnings(tags, destination)
    metadata = prepare_metadata(remove_gain(tags), preset)
    adapter = adapter_for(preset)
    adapter.validate_metadata(metadata)
    identity = adapter.resolve(preset, cancel)
    work = Path(tempfile.mkdtemp(prefix=".oac-save-", dir=destination.parent))
    try:
        raw = work / "working.pcm"
        checksums = PcmChecksums()
        region = SampleRange(SampleFramePosition(0), SampleFramePosition(audio.frames))
        with raw.open("xb") as stream:
            for block in audio.blocks(region, cancel):
                stream.write(block)
                checksums.update(block)
                if progress:
                    progress("Preparing audio", checksums.digest().frames, audio.frames)

        def changed(stage: str, frames: int) -> None:
            if progress:
                progress(stage, frames, audio.frames)

        staged = work / destination.name
        validation = adapter.encode(
            raw,
            staged,
            checksums.digest(),
            metadata,
            preset,
            identity,
            cancel,
            changed,
        )
        # The editor saves only formats it decodes again to check.
        if validation is None:
            raise ValueError("The saved file was not checked by decoding")
        digest = file_sha256(staged, cancel)
        replace_outputs(
            (Replacement(staged, destination, expected_sha256),), work, cancel
        )
    except RollbackError:
        # Original output links may still be needed to finish rollback.
        raise
    except BaseException as error:
        try:
            shutil.rmtree(work)
        except OSError as cleanup_error:
            error.add_note(f"Could not remove temporary folder {work}: {cleanup_error}")
        raise

    # Publication has succeeded. Cleanup must not hide the new output identity.
    cleanup_warning = ""
    try:
        shutil.rmtree(work)
    except OSError as error:
        cleanup_warning = f"Could not remove temporary folder {work}: {error}"
    return SavedAudio(
        path=destination,
        sha256=digest,
        validation=validation,
        warnings=warnings,
        cleanup_warning=cleanup_warning,
    )
