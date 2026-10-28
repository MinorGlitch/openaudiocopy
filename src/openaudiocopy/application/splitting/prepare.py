"""Resolve CUE references and freeze native output names and metadata before work."""

import hashlib
from dataclasses import replace
from pathlib import Path, PureWindowsPath
from uuid import uuid4

from openaudiocopy.audiofiles.metadata import FileMetadata as SourceMetadata
from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.export import split_cue
from openaudiocopy.core.cue.parser import MAX_CUE_BYTES, parse_cue
from openaudiocopy.core.cue.planning import plan_split
from openaudiocopy.core.models.encoding import AudioPicture, AudioTags
from openaudiocopy.core.models.tags import overlay_tags
from openaudiocopy.core.planning.naming import album_values, component, folder_parts
from openaudiocopy.encoding.plan import EncodingPlan, FileMetadata
from openaudiocopy.outputs.cue import render_cue

from .metadata import naming_metadata, resolve_metadata
from .model import CueSource, SplitOptions, SplitPlan
from .warnings import wave_metadata_warnings


def _reference(cue: Path, name: str) -> Path:
    if PureWindowsPath(name).drive and not Path(name).is_absolute():
        raise ValueError(f"CUE source uses an unavailable Windows path: {name}")
    path = (cue.parent / name.replace("\\", "/")).resolve(strict=True)
    if not path.is_file():
        raise ValueError(f"CUE source is not an audio file: {name}")
    if path.suffix.lower() not in (".wav", ".wave", ".flac", ".mp3"):
        raise ValueError(f"Only WAV, FLAC and MP3 files can be split: {name}")
    return path


def prepare_split(
    cue_path: Path,
    destination: Path,
    options: SplitOptions,
    cancel: CancellationToken,
    *,
    encoding: str = "auto",
) -> SplitPlan:
    cancel.check()
    cue_path = cue_path.resolve(strict=True)
    if not destination.is_dir():
        raise ValueError("Choose an existing output folder")
    with cue_path.open("rb") as stream:
        data = stream.read(MAX_CUE_BYTES + 1)
    document = parse_cue(data, encoding=encoding)
    sources = []
    metadata: dict[str, SourceMetadata] = {}
    for name in document.files:
        cancel.check()
        source = FileSource.inspect(_reference(cue_path, name), cancel)
        sources.append(CueSource(name, source))
        metadata[name] = read_file_metadata(source.path)

    first = next(iter(metadata.values()), None)
    document = resolve_metadata(
        document,
        {name: info.tags.values for name, info in metadata.items()},
        preference=options.metadata_preference,
    )
    album_tags = overlay_tags(document.tags, document.tracks[0].tags)
    album = document.album
    names = naming_metadata(album_tags, document.tracks[0].number)
    warnings = list(document.warnings)
    warnings.extend(w for info in metadata.values() for w in info.warnings)
    processing = options.processing
    if options.create_cue and processing.trim_silence:
        processing = replace(processing, trim_silence=False)
        warnings.append(
            "Silence trimming is disabled for CUE output to preserve indices."
        )
    layout = plan_split(
        document,
        {source.name: source.audio.frames for source in sources},
        options.mode,
        naming=options.naming,
        metadata=names,
        processing=processing,
    )
    cue_text = None
    if options.create_cue:
        cue = split_cue(document, layout, component(cue_path.stem + "-split") + ".cue")
        # Inherited audio-file tags have broader limits than CUE syntax. Check
        # the complete generated sheet before admitting any output work.
        cue_text = render_cue(cue)
        layout = replace(layout, output=replace(layout.output, cue_sheets=(cue,)))
        warnings.extend(cue.warnings)
    if not options.encodings or options.keep_wave:
        warnings.extend(
            wave_metadata_warnings(
                document,
                cue_text,
                has_artwork=any(info.tags.pictures for info in metadata.values()),
            )
        )
    values = album_values(album, names, len(document.tracks))
    folder = folder_parts(options.naming, values)
    directory = (
        destination.joinpath(*folder)
        if folder
        else destination / (component(cue_path.stem) + "-split-" + uuid4().hex[:12])
    )
    if not directory.resolve().is_relative_to(destination.resolve()):
        raise ValueError("Output folder resolves outside the selected destination")
    if directory.exists():
        raise FileExistsError(f"Output folder already exists: {directory}")

    file_tags = []
    for file in layout.output.files:
        track = next(
            t for t in document.tracks if t.number == file.spans[0].track_number
        )
        source_name = next(i.filename for i in track.indices if i.number == 1)
        source_metadata = metadata.get(source_name)
        tags = overlay_tags(document.tags, track.tags)
        # Metadata precedence and defaults are already resolved. Only output
        # geometry replaces values here.
        output_fields = {
            "TRACKNUMBER": str(track.number),
            "TRACKTOTAL": str(len(document.tracks)),
        }
        if file.index_number is not None:
            output_fields["INDEX"] = f"{file.index_number:02d}"
        tags = overlay_tags(tags, tuple(output_fields.items()))
        pictures = source_metadata.tags.pictures if source_metadata else ()
        if not pictures and first is not None:
            pictures = first.tags.pictures
        file_tags.append(
            FileMetadata(
                file.filename,
                AudioTags(
                    tags,
                    tuple(
                        AudioPicture(p.data, p.role, p.description) for p in pictures
                    ),
                ),
            )
        )
    encodings = EncodingPlan(
        layout.output,
        options.encodings,
        tuple(file_tags),
        directory,
        private_report_paths=options.private_report_paths,
    )
    return SplitPlan(
        cue_path,
        hashlib.sha256(data).hexdigest(),
        document,
        tuple(sources),
        layout,
        options,
        encodings,
        tuple(dict.fromkeys(warnings)),
    )
