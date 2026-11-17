"""Append source files as tracks or indices in the native disc layout."""

from dataclasses import replace
from pathlib import Path
from typing import Literal

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.tags import tag_text
from openaudiocopy.core.writing.model import (
    AudioSlice,
    DiscProject,
    DiscTrack,
    plan_disc,
)

from .project import OpenProject, track_from_source
from .sources import inspect_source

type AppendMode = Literal["tracks", "pregaps", "indices"]


def _append_index(track: DiscTrack, incoming: DiscTrack) -> DiscTrack:
    if track.pre_emphasis != incoming.pre_emphasis:
        raise ValueError(
            "Audio with different pre-emphasis settings needs separate tracks"
        )
    if len(track.indices) >= 98:
        raise ValueError("A track cannot contain more than 99 program indices")
    padding = (-track.frames) % 588
    pieces = track.audio
    if padding:
        pieces += (AudioSlice(None, 0, padding),)
    return replace(
        track,
        audio=(*pieces, *incoming.audio),
        indices=(*track.indices, track.frames + padding),
    )


def append_files(
    opened: OpenProject | None,
    paths: tuple[Path, ...],
    cancel: CancellationToken,
    *,
    mode: AppendMode = "tracks",
    add_gap: bool = False,
    copy_permitted: bool = True,
) -> OpenProject:
    """Apply a whole append operation, leaving the previous project unchanged."""
    cancel.check()
    if mode not in ("tracks", "pregaps", "indices"):
        raise ValueError("Choose whether to append tracks, stored pregaps or indices")
    if not 1 <= len(paths) <= 99:
        raise ValueError("Choose between 1 and 99 audio files")
    if opened is not None:
        for source in opened.sources:
            cancel.check()
            source.audio.check_identity()
    sources = tuple(inspect_source(path, cancel) for path in paths)
    tracks = list(opened.project.tracks) if opened is not None else []
    notices = list(opened.notices) if opened is not None else []

    for source in sources:
        cancel.check()
        incoming = replace(track_from_source(source), copy_permitted=copy_permitted)
        if mode == "indices" and tracks:
            tracks[-1] = _append_index(tracks[-1], incoming)
        else:
            if mode == "pregaps":
                sectors = source.frames // 588
                # As in EAC, a file's recorded audio becomes INDEX 00, with
                # INDEX 01 at two seconds, or halfway through a shorter file.
                position = 150 if sectors > 300 else sectors // 2
                if not position:
                    raise ValueError(
                        "The source is too short for INDEX 00 and INDEX 01"
                    )
                incoming = replace(incoming, index_one=position * 588)
            elif mode == "tracks" and add_gap and tracks:
                incoming = replace(incoming, pregap=150)
            tracks.append(incoming)
        if source.conversion:
            notices.append(
                f"{source.audio.path.name}: convert to 44.1 kHz, 16-bit stereo"
            )

    if opened is None:
        first = sources[0].metadata.tags.values
        project = DiscProject(
            tracks=tuple(tracks),
            title=tag_text(first, "ALBUM"),
            performer=tag_text(first, "ALBUMARTIST"),
            composer=tag_text(first, "COMPOSER"),
            catalog=tag_text(first, "BARCODE"),
        )
        all_sources = sources
    else:
        project = replace(opened.project, tracks=tuple(tracks))
        all_sources = (*opened.sources, *sources)
    plan_disc(project)
    unique_sources = tuple({source.name: source for source in all_sources}.values())
    for source in all_sources:
        cancel.check()
        source.audio.check_identity()
    cancel.check()
    return OpenProject(project, unique_sources, tuple(dict.fromkeys(notices)))
