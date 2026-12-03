"""Validate complete inputs, metadata and names before admitting conversion work."""

from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.audiofiles.validation import check_audio
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset, validate_presets
from openaudiocopy.core.models.formats import format_for_path
from openaudiocopy.core.pcm.emphasis_tags import EMPHASIS_FIELDS, regions_from_tags
from openaudiocopy.core.planning.emphasis import output_warnings
from openaudiocopy.encoding.adapter import adapter_for
from openaudiocopy.encoding.emphasis import output_tags
from openaudiocopy.encoding.input import prepare_metadata
from openaudiocopy.encoding.model import AudioFileInput, EncodingRequest
from openaudiocopy.outputs.replacement import file_sha256

from .model import ConversionOptions, ConversionPlan, ConversionProgress
from .naming import relative_name


def _input(
    audio: FileSource,
    cancel: CancellationToken,
    progress: Callable[[ConversionProgress], None],
) -> AudioFileInput:
    digest = check_audio(
        audio,
        cancel,
        lambda n: progress(
            ConversionProgress("Checking input", audio.path.name, n, audio.frames)
        ),
    )
    sha256 = file_sha256(audio.path, cancel)
    audio.check_identity()
    return AudioFileInput(audio.path, digest, audio.identity, sha256)


def _metadata_losses(tags: AudioTags, preset: OutputPreset) -> tuple[str, ...]:
    warnings = []
    if not preset.write_tags and tags.values:
        warnings.append("Metadata tags will not be retained.")
    if not preset.embed_cover and tags.pictures:
        warnings.append("Artwork will not be retained.")
    return tuple(warnings)


def prepare_conversion(
    paths: tuple[Path, ...],
    destination: Path,
    options: ConversionOptions,
    cancel: CancellationToken,
    progress: Callable[[ConversionProgress], None] = lambda _: None,
) -> ConversionPlan:
    validate_presets(options.presets)
    if not paths or len(paths) > 1000:
        raise ValueError("Choose between 1 and 1,000 input files")
    if not options.presets or any(not p.enabled for p in options.presets):
        raise ValueError("Choose at least one enabled output preset")
    destination = destination.resolve(strict=True)
    if not destination.is_dir():
        raise ValueError("Choose an existing output folder")
    identifier = uuid4().hex
    directory = destination / ("Converted audio-" + identifier[:12])
    identities = {
        preset.identifier: adapter_for(preset).resolve(preset, cancel)
        for preset in options.presets
    }
    seen_inputs = set()
    seen_outputs = set()
    requests = []
    warnings = []
    for path in paths:
        cancel.check()
        format_for_path(path)
        audio = FileSource.inspect(path, cancel)
        if audio.identity[:2] in seen_inputs:
            raise ValueError("The same input file was selected more than once")
        seen_inputs.add(audio.identity[:2])
        if audio.frames == 0:
            raise ValueError("The input file contains no audio")
        metadata = read_file_metadata(audio.path)
        tags = metadata.tags
        source = _input(audio, cancel, progress)
        name = relative_name(audio.path, tags.values, audio.frames, options.naming)
        for preset in options.presets:
            if preset.codec == "wav" and audio.frames * 4 > 0xFFFFFFFF - 36:
                raise ValueError("Input is too long for a RIFF WAV file")
            adapter = adapter_for(preset)
            adapter.validate_metadata(prepare_metadata(tags, preset))
            output = (
                directory
                / preset.identifier
                / name.parent
                / (name.name + preset.extension)
            )
            key = str(output).casefold()
            if key in seen_outputs:
                raise ValueError(
                    f"Several inputs produce the same output name: {output.name}"
                )
            seen_outputs.add(key)
            if output.exists() or output.is_symlink():
                raise FileExistsError(output)
            emphasis = (
                regions_from_tags(tags, audio.frames)
                if preset.deemphasis
                or any(k.upper() in EMPHASIS_FIELDS for k, _ in tags.values)
                else ()
            )
            losses = (
                metadata.warnings
                + _metadata_losses(tags, preset)
                + output_warnings(
                    emphasis,
                    corrected=preset.deemphasis,
                    tags=preset.write_tags,
                    cue=False,
                )
            )
            warnings.extend(
                f"{audio.path.name} → {preset.name}: {text}" for text in losses
            )
            request = EncodingRequest(
                source=source,
                destination=output,
                preset=preset,
                identity=identities[preset.identifier],
                tags=tags,
                track_numbers=(),
                source_filename=str(audio.path),
                report_directory=directory,
                private_report_paths=options.private_report_paths,
                batch_id=identifier,
                metadata_warnings=losses,
                emphasis=emphasis,
                id3=options.id3,
            )
            output_tags(request)
            requests.append(request)
    return ConversionPlan(identifier, directory, tuple(requests), tuple(warnings))
