"""EAC's Index Edit on the CD layout: the index rows and what each may change.

The layout lists one row per index: INDEX 00 when a track has a pregap, INDEX
01 and any further indices. Positions are CD sectors on the disc. As in EAC:

- an index inside a track's recorded audio moves by its absolute or relative
  time, never before the row above it;
- an INDEX 00 row of generated silence is a gap: its length changes, and the
  rows after it move with it;
- the start of a track's audio stays where it is;
- the track's ISRC and its Copy protected and Pre-emphasis flags apply to every
  selected row, a mixed choice leaving each track as it was.

OAC keeps the flags per track, so a row's flags are its track's.
"""

from dataclasses import dataclass, replace
from enum import StrEnum

from openaudiocopy.core.disc_metadata.identifiers import valid_isrc
from openaudiocopy.core.writing.model import DiscProject, DiscTrack, WritePlan

# Samples in a CD sector, the unit indices are kept in within a track.
SAMPLES_PER_SECTOR = 588
ISRC_LENGTH = 12
# Times in EAC's mm:ss.ff, minutes up to 89 as its parser accepts.
MAX_MINUTES = 89

ILLEGAL_ISRC = "Illegal characters in ISRC !"
ISRC_LENGTH_WRONG = "Length of ISRC is not correct !"
INTERSECTS = "Time position intersects with previous index !"
ABSOLUTE_FORMAT = "Time format of absolute time is not correct !"
GAP_FORMAT = "Time format of gap length is not correct !"
RELATIVE_FORMAT = "Time format of relative time is not correct !"


class RowKind(StrEnum):
    # An index in recorded audio: its times can change.
    TIMES = "times"
    # INDEX 00 of generated silence: its length can change.
    GAP = "gap"
    # The start of a track's audio: shown, not changed.
    FIXED = "fixed"


@dataclass(frozen=True, slots=True)
class IndexRow:
    track: int  # the track's place in the project
    number: int  # the track number on the disc
    index: int
    start: int  # absolute sector
    end: int
    # The position in the track's audio, in sectors; 0 for INDEX 00.
    relative: int
    kind: RowKind

    @property
    def point(self) -> tuple[int, int]:
        return (self.track, self.index)


def index_rows(plan: WritePlan) -> tuple[IndexRow, ...]:
    """The layout's rows, in disc order."""
    rows: list[IndexRow] = []
    for place, track in enumerate(plan.tracks):
        metadata = track.metadata
        points = [(1, track.index_one), *enumerate(track.indices, 2)]
        if metadata.pregap or metadata.index_one:
            # The first track's mandatory two seconds come before its gap.
            points.insert(0, (0, track.start + (150 if place == 0 else 0)))
        for position, (index, start) in enumerate(points):
            end = points[position + 1][1] if position + 1 < len(points) else track.end
            if index == 0:
                relative = 0
                kind = RowKind.GAP if metadata.pregap else RowKind.FIXED
            elif index == 1:
                relative = metadata.index_one // SAMPLES_PER_SECTOR
                # INDEX 01 at the start of the track's audio starts its file.
                kind = RowKind.TIMES if metadata.index_one else RowKind.FIXED
            else:
                relative = metadata.indices[index - 2] // SAMPLES_PER_SECTOR
                kind = RowKind.TIMES
            rows.append(
                IndexRow(place, track.number, index, start, end, relative, kind)
            )
    return tuple(rows)


def parse_time(text: str) -> int | None:
    """EAC's mm:ss.ff as sectors, or None when the format is wrong."""
    minutes, colon, rest = text.strip().partition(":")
    seconds, dot, frames = rest.partition(".")
    if not colon or not dot:
        return None
    if not all(part.isdigit() for part in (minutes, seconds, frames)):
        return None
    m, s, f = int(minutes), int(seconds), int(frames)
    if m > MAX_MINUTES or s > 59 or f > 74:
        return None
    return (m * 60 + s) * 75 + f


def move_index(
    project: DiscProject, rows: tuple[IndexRow, ...], row: IndexRow, absolute: int
) -> DiscProject:
    """Move an index in recorded audio to a new absolute sector."""
    if row.kind != RowKind.TIMES:
        raise ValueError("This index starts its track's audio and cannot move")
    previous = rows[rows.index(row) - 1] if rows.index(row) else None
    if previous is not None and absolute <= previous.start:
        raise ValueError(INTERSECTS)
    moved = (absolute - row.start) * SAMPLES_PER_SECTOR
    track = project.tracks[row.track]
    if row.index == 1:
        track = replace(track, index_one=track.index_one + moved)
    else:
        indices = list(track.indices)
        indices[row.index - 2] += moved
        track = replace(track, indices=tuple(indices))
    return _with_track(project, row.track, track)


def set_gap(project: DiscProject, row: IndexRow, length: int) -> DiscProject:
    """Change an INDEX 00 gap's length; the rows after it move with it."""
    if row.kind != RowKind.GAP:
        raise ValueError("Only a gap of silence has a length to change")
    track = project.tracks[row.track]
    silence = track.pregap + length - (row.end - row.start)
    if silence < 0:
        raise ValueError("The gap cannot be shorter than its recorded audio")
    return _with_track(project, row.track, replace(track, pregap=silence))


def check_isrc(text: str) -> str:
    """An ISRC as EAC accepts it: empty, or twelve letters and digits."""
    value = text.strip().upper()
    if not value:
        return ""
    if not value.isascii() or not value.isalnum():
        raise ValueError(ILLEGAL_ISRC)
    if len(value) != ISRC_LENGTH:
        raise ValueError(ISRC_LENGTH_WRONG)
    if not valid_isrc(value):
        raise ValueError(ILLEGAL_ISRC)
    return value


def set_isrc(project: DiscProject, place: int, text: str) -> DiscProject:
    """A track's ISRC, checked as EAC checks it; empty clears it."""
    isrc = check_isrc(text)
    track = project.tracks[place]
    if isrc == track.isrc:
        return project
    return _with_track(project, place, replace(track, isrc=isrc))


def set_flags(
    project: DiscProject,
    tracks: set[int],
    *,
    copy_protected: bool | None,
    pre_emphasis: bool | None,
) -> DiscProject:
    """Set the selected tracks' flags; None leaves each track as it was."""
    for place in sorted(tracks):
        track = project.tracks[place]
        if copy_protected is not None:
            track = replace(track, copy_permitted=not copy_protected)
        if pre_emphasis is not None:
            track = replace(track, pre_emphasis=pre_emphasis)
        project = _with_track(project, place, track)
    return project


def _with_track(project: DiscProject, place: int, track: DiscTrack) -> DiscProject:
    tracks = list(project.tracks)
    tracks[place] = track
    return replace(project, tracks=tuple(tracks))
