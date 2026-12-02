"""Plan immutable playlist members; resolve durations from validated outputs."""

from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.output import AudioFile, OutputMode
from openaudiocopy.core.models.playlist import PlaylistEntry
from openaudiocopy.core.planning.output_paths import OutputSet, playlist_filename
from openaudiocopy.outputs.playlist import playlist_encoding, render_playlist

from .plan import EncodingPlan


@dataclass(frozen=True, slots=True)
class PlaylistMember:
    destination: Path
    source_filename: str
    title: str


@dataclass(frozen=True, slots=True)
class PlaylistDependency:
    destination: Path
    members: tuple[PlaylistMember, ...]
    extended: bool
    encoding: str


def _field(tags: AudioTags, key: str) -> str:
    return "; ".join(value for name, value in tags.values if name == key and value)


def _title(file: AudioFile, tags: AudioTags, mode: OutputMode) -> str:
    title = _field(tags, "TITLE") or Path(file.filename).stem
    if mode == OutputMode.RANGE:
        title = Path(file.filename).stem
    if file.index_number is not None:
        title += f" - Index {file.index_number:02d}"
    artist = _field(tags, "ARTIST")
    return f"{artist} - {title}" if artist else title


def plan_playlist(
    plan: EncodingPlan, root: Path, output: OutputSet
) -> PlaylistDependency:
    """The playlist of one output set's files, in that set's folder."""
    members = tuple(
        PlaylistMember(
            destination=output.destination(root, file.filename),
            source_filename=file.filename,
            title=_title(file, plan.tags_for(file), plan.output.mode),
        )
        for file in plan.output.files
    )
    if not members:
        raise ValueError("A playlist needs planned audio files")

    name = playlist_filename(
        plan.output.mode,
        plan.output.files[0].filename,
        _field(plan.tags_for(plan.output.files[0]), "ALBUM"),
        plan.playlist.extension,
    )
    destination = output.directory(root) / name
    dependency = PlaylistDependency(
        destination=destination,
        members=members,
        extended=plan.playlist.extended,
        encoding=playlist_encoding(plan.playlist),
    )
    # Fail before reading audio when the requested text encoding cannot preserve
    # filenames. Actual durations are filled in from final output digests.
    render_playlist(
        tuple(PlaylistEntry(member.destination, 0, member.title) for member in members),
        destination,
        extended=dependency.extended,
        encoding=dependency.encoding,
    )
    return dependency
