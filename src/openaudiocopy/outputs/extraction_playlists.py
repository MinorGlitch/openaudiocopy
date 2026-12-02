"""Build a WAV playlist only from a complete set of checked extraction outputs."""

from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import OutputFileResult
from openaudiocopy.core.models.playlist import PlaylistEntry
from openaudiocopy.core.planning.output_paths import primary_set
from openaudiocopy.encoding.plan import EncodingPlan
from openaudiocopy.encoding.playlist import plan_playlist

from .playlist import render_playlist
from .publication import publish_files
from .wave import check_wave


def publish_wave_playlist(
    plan: EncodingPlan,
    outputs: tuple[OutputFileResult, ...],
    root: Path,
    staging: Path,
    cancel: CancellationToken,
) -> tuple[Path, ...]:
    """The WAV files' playlist, written when no preset is used."""
    if not plan.playlist.enabled:
        return ()
    playlist = plan_playlist(plan, root, primary_set(plan.output_sets))
    completed = {
        (item.path, item.source_filename): item
        for item in outputs
        if item.checked and item.preset is None
    }
    if any(
        (member.destination, member.source_filename) not in completed
        for member in playlist.members
    ):
        return ()

    entries = []
    for member in playlist.members:
        cancel.check()
        output = completed[member.destination, member.source_filename]
        check_wave(output.path, output.digest, cancel, lambda _done: None)
        entries.append(PlaylistEntry(output.path, output.digest.frames, member.title))
    content = render_playlist(
        tuple(entries),
        playlist.destination,
        extended=playlist.extended,
        encoding=playlist.encoding,
    )
    staged = staging / playlist.destination.name
    with staged.open("xb") as target:
        target.write(content)
    return publish_files(((staged, playlist.destination),), cancel)
