"""Edits to a disc layout: deleting indices and tracks, and reordering tracks."""

from dataclasses import replace

from .model import DiscProject


def remove_points(
    project: DiscProject, points: set[tuple[int, int]]
) -> DiscProject | None:
    """Delete selected tracks and indices; None when no track remains.

    A selected INDEX 01 deletes its whole track. INDEX 00 removes the track's
    stored pregap, and later indices merge into the one before them.
    """
    tracks = []
    for row, track in enumerate(project.tracks):
        indices = {index for selected, index in points if selected == row}
        if 1 in indices:
            continue
        if 0 in indices:
            track = replace(track, index_one=0, pregap=0)
        kept = tuple(
            position
            for number, position in enumerate(track.indices, 2)
            if number not in indices
        )
        tracks.append(replace(track, indices=kept))

    if not tracks:
        return None
    return replace(project, tracks=tuple(tracks))


def move_tracks(
    project: DiscProject, rows: set[int], distance: int
) -> tuple[DiscProject, set[int]]:
    """Move selected tracks one place up or down together, as a block."""
    if distance not in (-1, 1):
        raise ValueError("Tracks move one place at a time")
    tracks = list(project.tracks)
    if not rows or min(rows) + distance < 0 or max(rows) + distance >= len(tracks):
        return project, set(rows)

    order = sorted(rows, reverse=distance > 0)
    for row in order:
        tracks[row], tracks[row + distance] = tracks[row + distance], tracks[row]
    moved = {row + distance for row in rows}
    return replace(project, tracks=tuple(tracks)), moved


def place_tracks(
    project: DiscProject, rows: set[int], before: int
) -> tuple[DiscProject, set[int]]:
    """Move selected tracks, in order, to just before another track position.

    `before` counts positions in the current layout, so len(tracks) means the
    end of the disc. Returns the new layout and the moved tracks' rows.
    """
    tracks = project.tracks
    if not rows or not all(0 <= row < len(tracks) for row in rows):
        raise ValueError("Choose tracks on this disc")
    if not 0 <= before <= len(tracks):
        raise ValueError("Choose a track position on this disc")

    moving = [tracks[row] for row in sorted(rows)]
    rest = [track for row, track in enumerate(tracks) if row not in rows]
    insert = before - sum(1 for row in rows if row < before)
    placed = (*rest[:insert], *moving, *rest[insert:])
    moved = set(range(insert, insert + len(moving)))
    return replace(project, tracks=placed), moved
