"""CUE text is another view of a validated native disc project."""

import os
from dataclasses import replace
from pathlib import Path
from tempfile import mkstemp

from openaudiocopy.application.cue_text import parse_cue_text
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.output import AlbumMetadata, CueIndex, CueSheet, CueTrack
from openaudiocopy.core.models.units import SampleFramePosition
from openaudiocopy.core.writing.model import (
    AudioSlice,
    DiscProject,
    DiscTrack,
    plan_disc,
)
from openaudiocopy.outputs.cue import render_cue

from .project import OpenProject, open_cue_document


def open_cue_text(
    text: str,
    path: Path,
    cancel: CancellationToken,
    *,
    cdtext_block: int | None = None,
) -> OpenProject:
    """Validate edited text before its caller replaces the current layout."""
    path = path.resolve()
    document = parse_cue_text(
        text.encode("utf-8"), path, cancel, cdtext_block=cdtext_block
    )
    return open_cue_document(document, path.parent, cancel)


def _filename(source: Path, cue: Path) -> str:
    try:
        name = os.path.relpath(source, cue.parent)
    except ValueError:
        # On Windows, a source on another drive needs an absolute reference.
        name = str(source)
    return name.replace(os.sep, "/")


def _source_names(opened: OpenProject, path: Path) -> dict[str, str]:
    sources = {source.name: source for source in opened.sources}
    order = []
    position = 0
    previous = None
    for track in opened.project.tracks:
        for piece in track.audio:
            if piece.source is None:
                raise ValueError(
                    "CUE cannot preserve silence inside source slices. Save a project."
                )
            source = sources[piece.source]
            if source.conversion:
                raise ValueError(
                    "Convert the source to CD format before saving a CUE sheet. "
                    "A project can retain the conversion settings."
                )
            if piece.source != previous:
                if previous is not None and position != sources[previous].frames:
                    raise ValueError(
                        "CUE cannot preserve trimmed file endings. Save a project."
                    )
                if piece.source in order:
                    raise ValueError("CUE cannot repeat a source file. Save a project.")
                order.append(piece.source)
                position = 0
                previous = piece.source
            if piece.start != position:
                raise ValueError(
                    "CUE cannot preserve skipped source audio. Save a project."
                )
            position += piece.frames
            if position > source.frames:
                raise ValueError("Disc audio lies outside its source")
    if previous is None or position != sources[previous].frames:
        raise ValueError("CUE cannot preserve trimmed file endings. Save a project.")
    return {name: _filename(sources[name].audio.path, path) for name in order}


def _indices(track: DiscTrack, names: dict[str, str]) -> tuple[CueIndex, ...]:
    markers = []
    if track.index_one:
        if track.pregap:
            raise ValueError(
                "CUE cannot combine stored INDEX 00 audio with generated pregap "
                "silence on one track. Save a project."
            )
        markers.append((0, 0))
    markers.extend(enumerate((track.index_one, *track.indices), 1))
    indices = []
    for number, position in markers:
        start = 0
        for piece in track.audio:
            if start <= position < start + piece.frames:
                assert piece.source is not None
                indices.append(
                    CueIndex(
                        number=number,
                        filename=names[piece.source],
                        frame=SampleFramePosition(piece.start + position - start),
                    )
                )
                break
            start += piece.frames
        else:
            raise ValueError("A track index lies outside its source")
    return tuple(indices)


def _joined_slices(project: DiscProject) -> DiscProject:
    tracks = []
    for track in project.tracks:
        pieces: list[AudioSlice] = []
        for piece in track.audio:
            if (
                pieces
                and pieces[-1].source == piece.source
                and pieces[-1].start + pieces[-1].frames == piece.start
            ):
                pieces[-1] = replace(
                    pieces[-1], frames=pieces[-1].frames + piece.frames
                )
            else:
                pieces.append(piece)
        tracks.append(replace(track, audio=tuple(pieces)))
    return replace(project, tracks=tuple(tracks), prefix=())


def render_project_cue(
    opened: OpenProject, path: Path, cancel: CancellationToken
) -> str:
    """Export only when parsing the result preserves audio, indices and metadata."""
    cancel.check()
    plan_disc(opened.project)
    if any(piece.source is not None for piece in opened.project.prefix):
        raise ValueError("CUE cannot preserve physical lead-in audio. Save a project.")
    path = path.resolve()
    for source in opened.sources:
        cancel.check()
        source.audio.check_identity()
    names = _source_names(opened, path)
    tracks = []
    for number, track in enumerate(opened.project.tracks, 1):
        pregap = track.pregap
        if number == 1 and pregap:
            pregap += 150
        flags = tuple(
            flag
            for flag, enabled in (
                ("PRE", track.pre_emphasis),
                ("DCP", track.copy_permitted),
            )
            if enabled
        )
        tracks.append(
            CueTrack(
                number=number,
                title=track.title,
                performer=track.performer,
                indices=_indices(track, names),
                silence_pregap_sectors=pregap,
                silence_postgap_sectors=track.postgap,
                flags=flags,
                tags=(
                    ("TITLE", track.title),
                    ("ARTIST", track.performer),
                    ("COMPOSER", track.composer),
                    ("ISRC", track.isrc),
                ),
            )
        )
    project = opened.project
    sheet = CueSheet(
        filename=path.name,
        session_number=1,
        album=AlbumMetadata(title=project.title, performer=project.performer),
        tracks=tuple(tracks),
        tags=(
            ("ALBUM", project.title),
            ("ALBUMARTIST", project.performer),
            ("COMPOSER", project.composer),
            ("BARCODE", project.catalog),
        ),
    )
    if sheet.audio_filenames != tuple(names.values()):
        raise ValueError(
            "Each source file needs a track or index at its beginning in CUE. "
            "Save a project to retain this layout."
        )
    text = render_cue(sheet)
    imported = open_cue_text(text, path, cancel)
    if _joined_slices(imported.project) != _joined_slices(project):
        raise ValueError(
            "CUE cannot preserve this layout or its text exactly. Save a project."
        )
    for source in opened.sources:
        source.audio.check_identity()
    cancel.check()
    return text


def save_project_cue(
    opened: OpenProject, path: Path, cancel: CancellationToken
) -> Path:
    """Atomically save a checked CUE without replacing an audio source."""
    if path.suffix.lower() != ".cue":
        raise ValueError("Choose a .cue filename")
    path = path.resolve()
    for source in opened.sources:
        if path == source.audio.path or (
            path.exists() and path.samefile(source.audio.path)
        ):
            raise ValueError("Choose a CUE filename other than an audio source")
    text = render_project_cue(opened, path, cancel)
    cancel.check()
    descriptor, name = mkstemp(prefix=".oac-cue-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(text.encode("utf-8-sig"))
            stream.flush()
            os.fsync(stream.fileno())
        cancel.check()
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return path
