"""Resolve CUE references and freeze native output names and metadata before work."""

import hashlib
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from openaudiocopy.application.cue_sources import CueFiles, find_cue_sources
from openaudiocopy.application.cue_text import read_cue_text
from openaudiocopy.audiofiles.metadata import FileMetadata as SourceMetadata
from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.emphasis import cue_emphasis, cue_emphasis_for_output
from openaudiocopy.core.cue.export import split_cue
from openaudiocopy.core.cue.model import CueDocument
from openaudiocopy.core.cue.planning import plan_split
from openaudiocopy.core.models.encoding import AudioPicture, AudioTags
from openaudiocopy.core.models.formats import format_for_path
from openaudiocopy.core.models.tags import overlay_tags
from openaudiocopy.core.pcm.emphasis_tags import EMPHASIS_FIELDS
from openaudiocopy.core.planning.emphasis import output_regions, output_warnings
from openaudiocopy.core.planning.naming import album_values, component, folder_parts
from openaudiocopy.core.planning.output_paths import (
    folder_sets,
    plan_output_sets,
    primary_set,
    refuse_collisions,
)
from openaudiocopy.encoding.plan import EncodingPlan, FileMetadata
from openaudiocopy.outputs.cue import render_cue

from .metadata import naming_metadata, resolve_metadata
from .model import CueSource, SplitOptions, SplitPlan
from .warnings import wave_metadata_warnings


def _references(cue: Path, document: CueDocument) -> CueFiles:
    found = find_cue_sources(
        cue.parent,
        document.files,
        one_per_track=len(document.files) == len(document.tracks),
    )
    for path in found.paths.values():
        format_for_path(path)
    return found


def prepare_split(
    cue_path: Path,
    destination: Path,
    options: SplitOptions,
    cancel: CancellationToken,
    *,
    encoding: str = "auto",
    cdtext_block: int | None = None,
) -> SplitPlan:
    cancel.check()
    cue_path = cue_path.resolve(strict=True)
    if not destination.is_dir():
        raise ValueError("Choose an existing output folder")
    data, document = read_cue_text(
        cue_path, cancel, encoding=encoding, cdtext_block=cdtext_block
    )
    sources = []
    metadata: dict[str, SourceMetadata] = {}
    found = _references(cue_path, document)
    for name in document.files:
        cancel.check()
        source = FileSource.inspect(found.paths[name], cancel)
        sources.append(CueSource(name, source))
        metadata[name] = read_file_metadata(source.path)

    first = next(iter(metadata.values()), None)
    document, emphasis = cue_emphasis(
        document,
        {source.name: source.audio.frames for source in sources},
        {name: info.tags for name, info in metadata.items()},
    )
    document = resolve_metadata(
        document,
        {
            name: tuple(
                p for p in info.tags.values if p[0].upper() not in EMPHASIS_FIELDS
            )
            for name, info in metadata.items()
        },
        preference=options.metadata_preference,
    )
    album_tags = overlay_tags(document.tags, document.tracks[0].tags)
    album = document.album
    names = naming_metadata(album_tags, document.tracks[0].number)
    warnings = [*found.notices, *document.warnings]
    if any(track.pregap or track.postgap for track in document.tracks):
        warnings.append(
            "Declared PREGAP/POSTGAP silence is not recorded audio "
            "and is not synthesized when splitting."
        )
    warnings.extend(w for info in metadata.values() for w in info.warnings)
    if not options.encodings or options.keep_wave:
        warnings.extend(
            output_warnings(
                emphasis,
                corrected=False,
                tags=False,
                # Kept WAV files share no sheet: it names the preset's.
                cue=options.create_cue and not options.encodings,
            )
        )
    for preset in options.encodings:
        warnings.extend(
            output_warnings(
                emphasis,
                corrected=preset.deemphasis,
                tags=preset.write_tags and preset.codec != "wav",
                cue=options.create_cue,
            )
        )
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
        document, requires_tags = cue_emphasis_for_output(document, layout, emphasis)
        if requires_tags and (
            not options.encodings
            or options.keep_wave
            or any(
                (not p.write_tags or p.codec == "wav") and not p.deemphasis
                for p in options.encodings
            )
        ):
            raise ValueError(
                "Pre-emphasis changes inside a CUE track. Use a tagged output "
                "or a corrected copy; an untagged file and CUE cannot retain "
                "these changes."
            )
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
                output_regions(file, emphasis),
            )
        )
    # As in an extraction, the first preset writes beside the WAV files and
    # an additional preset in its own folder template, below the destination.
    output_sets = plan_output_sets(
        options.encodings,
        keep_wave=options.keep_wave,
        album_folder=directory.relative_to(destination).parts,
        render_folder=lambda template: folder_parts(
            replace(options.naming, folder=template), values
        ),
    )
    files = [
        (item, item.relative(item.filename(file.filename)))
        for item in output_sets
        for file in layout.output.files
    ]
    for item in folder_sets(output_sets):
        files.extend(
            (item, item.relative(cue.filename)) for cue in layout.output.cue_sheets
        )
    refuse_collisions(files, primary_set(output_sets))
    encodings = EncodingPlan(
        output=layout.output,
        output_sets=output_sets,
        metadata=tuple(file_tags),
        destination=destination,
        private_report_paths=options.private_report_paths,
        id3=options.id3,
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
