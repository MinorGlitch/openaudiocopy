"""Import files and CUE layouts into the same editable disc project."""

from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from openaudiocopy.application.cue_text import read_cue_text
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.emphasis import cue_emphasis
from openaudiocopy.core.cue.model import CueDocument, SplitMode
from openaudiocopy.core.cue.planning import plan_split
from openaudiocopy.core.models.emphasis import Emphasis
from openaudiocopy.core.models.tags import tag_text
from openaudiocopy.core.pcm.emphasis_tags import EMPHASIS_FIELDS, regions_from_tags
from openaudiocopy.core.writing.model import (
    AudioSlice,
    DiscProject,
    DiscTrack,
    plan_disc,
)

from .sources import DiscSource, inspect_source


@dataclass(frozen=True, slots=True)
class OpenProject:
    project: DiscProject
    sources: tuple[DiscSource, ...]
    notices: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        pieces = (
            *self.project.prefix,
            *(p for t in self.project.tracks for p in t.audio),
        )
        required = {piece.source for piece in pieces if piece.source is not None}
        sources = {source.name: source for source in self.sources}
        if not required.issubset(sources):
            raise ValueError("A disc audio source is missing")

        # Editing a project releases dependencies belonging only to removed tracks.
        object.__setattr__(
            self, "sources", tuple(s for name, s in sources.items() if name in required)
        )


def _emphasis(states: set[Emphasis]) -> bool:
    if states.intersection((Emphasis.CONFLICT, Emphasis.UNKNOWN)):
        raise ValueError("Resolve the track's pre-emphasis setting before writing")
    if Emphasis.PRESENT in states and len(states) > 1:
        raise ValueError("Pre-emphasis changes inside a track; split it before writing")
    return states == {Emphasis.PRESENT}


def track_from_source(source: DiscSource) -> DiscTrack:
    tags = source.metadata.tags
    present = any(key.upper() in EMPHASIS_FIELDS for key, _ in tags.values)
    emphasis = False
    if present:
        emphasis = _emphasis(
            {r.status for r in regions_from_tags(tags, source.audio.frames)},
        )
    return DiscTrack(
        audio=(AudioSlice(source.name, 0, source.frames),),
        title=tag_text(tags.values, "TITLE") or source.audio.path.stem,
        performer=tag_text(tags.values, "ARTIST"),
        composer=tag_text(tags.values, "COMPOSER"),
        isrc=tag_text(tags.values, "ISRC"),
        pre_emphasis=emphasis,
    )


def open_files(paths: tuple[Path, ...], cancel: CancellationToken) -> OpenProject:
    if not 1 <= len(paths) <= 99:
        raise ValueError("Choose between 1 and 99 audio files")
    sources = tuple(inspect_source(path, cancel) for path in paths)
    tracks = []
    notices = []
    for source in sources:
        tracks.append(track_from_source(source))
        if source.conversion:
            notices.append(
                f"{source.audio.path.name}: convert to 44.1 kHz, 16-bit stereo"
            )
    first = sources[0].metadata.tags.values
    project = DiscProject(
        tracks=tuple(tracks),
        title=tag_text(first, "ALBUM"),
        performer=tag_text(first, "ALBUMARTIST"),
        composer=tag_text(first, "COMPOSER"),
        catalog=tag_text(first, "BARCODE"),
    )
    plan_disc(project)
    return OpenProject(project, sources, tuple(notices))


def open_cue(
    path: Path,
    cancel: CancellationToken,
    *,
    encoding: str = "auto",
    cdtext_block: int | None = None,
) -> OpenProject:
    path = path.resolve(strict=True)
    _, document = read_cue_text(
        path, cancel, encoding=encoding, cdtext_block=cdtext_block
    )
    return open_cue_document(document, path.parent, cancel)


def open_cue_document(
    document: CueDocument, directory: Path, cancel: CancellationToken
) -> OpenProject:
    """Build a native project from the same document used by file and text input."""
    cancel.check()
    sources = {}
    for name in document.files:
        cancel.check()
        if PureWindowsPath(name).drive and not Path(name).is_absolute():
            raise ValueError("The CUE refers to an unavailable Windows path")
        source = inspect_source(directory / name.replace("\\", "/"), cancel)
        if source.conversion:
            raise ValueError(
                "CUE sources must already have CD format to retain exact indices"
            )
        sources[name] = source
    sizes = {name: source.frames for name, source in sources.items()}
    document, emphasis = cue_emphasis(
        document,
        sizes,
        {name: s.metadata.tags for name, s in sources.items()},
    )
    split = plan_split(document, sizes, SplitMode.CORRECTED)
    offsets = {source.filename: source.timeline.start for source in split.sources}
    if document.tracks[0].indices[0].frame != 0:
        raise ValueError("Audio before the first CUE index needs an explicit INDEX 00")
    tracks = []
    notices = [*document.warnings, *_cue_metadata_notices(document)]
    for expected, (track, file) in enumerate(
        zip(document.tracks, split.files, strict=True), 1
    ):
        if track.number != expected:
            raise ValueError(
                "An authored CD must use consecutive track numbers from 01"
            )
        if any(flag in ("4CH", "SCMS") for flag in track.flags):
            raise ValueError(
                "Four-channel and SCMS CUE flags are unsupported by this stereo project"
            )
        start = file.output.spans[0].source.start
        stop = file.output.spans[-1].source.end
        indices = tuple(
            (i.number, offsets[i.filename] + i.frame - start) for i in track.indices
        )
        numbers = tuple(number for number, _ in indices if number >= 1)
        if numbers != tuple(range(1, len(numbers) + 1)):
            raise ValueError("Track indices must be consecutive from INDEX 01")
        pregap = track.pregap
        if expected == 1:
            # CUE PREGAP includes track 1's mandatory -150..-1 prefix.
            # Our model stores only additional generated silence here.
            pregap = max(0, pregap - 150)
            if 0 < track.pregap < 150:
                notices.append(
                    "The first track requires a two-second prefix; "
                    "the shorter CUE PREGAP uses that minimum."
                )
        performer = track.performer
        if not any(name == "ARTIST" for name, _value in track.tags):
            performer = document.album.performer

        tracks.append(
            DiscTrack(
                audio=tuple(
                    AudioSlice(
                        sources[p.filename].name, p.region.start, p.region.frames
                    )
                    for p in file.pieces
                ),
                index_one=next(frame for number, frame in indices if number == 1),
                indices=tuple(frame for number, frame in indices if number > 1),
                pregap=pregap,
                postgap=track.postgap,
                title=track.title,
                performer=performer,
                composer=track.composer,
                isrc=tag_text(track.tags, "ISRC"),
                pre_emphasis=_emphasis(
                    {r.status for r in emphasis if r.start < stop and start < r.end}
                ),
                copy_permitted="DCP" in track.flags,
            ),
        )
    project = DiscProject(
        tracks=tuple(tracks),
        title=document.album.title,
        performer=document.album.performer,
        composer=tag_text(document.tags, "COMPOSER"),
        catalog=tag_text(document.tags, "BARCODE"),
    )
    plan_disc(project)
    return OpenProject(project, tuple(sources.values()), tuple(notices))


def _cue_metadata_notices(document: CueDocument) -> tuple[str, ...]:
    missing = set()
    joined = set()
    for tags, supported in (
        (document.tags, {"ALBUM", "ALBUMARTIST", "COMPOSER", "BARCODE"}),
        *((t.tags, {"TITLE", "ARTIST", "COMPOSER", "ISRC"}) for t in document.tracks),
    ):
        counts = Counter(name for name, _value in tags)
        missing.update(set(counts) - supported - EMPHASIS_FIELDS)
        joined.update(name for name in supported if counts[name] > 1)

    notices = []
    if missing:
        notices.append(
            "The disc layout does not retain these CUE fields: "
            + ", ".join(sorted(missing))
            + ". The original CUE is unchanged."
        )
    if joined:
        notices.append(
            "The disc layout stores one value for these repeated CUE fields: "
            + ", ".join(sorted(joined))
            + ". The original CUE is unchanged."
        )
    return tuple(notices)
