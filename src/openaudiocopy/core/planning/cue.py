"""Map discovered disc indices into the actual output files, never guessed gaps."""

import re
from importlib.metadata import version

from openaudiocopy.core.identifiers import cddb_id
from openaudiocopy.core.layout.edges import MIN_CD_LBA
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.output import (
    AlbumMetadata,
    AudioFile,
    CueEncoding,
    CueIndex,
    CueSheet,
    CueTrack,
)
from openaudiocopy.core.models.tags import TagValues, edit_tag_fields, tag_text
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFramePosition,
    sector_position,
)

from .data_boundary import assumed_data_boundary
from .track import PlannedTrack

_TEXT_TAGS = frozenset({"TITLE", "ARTIST", "ALBUM", "ALBUMARTIST", "COMPOSER"})
# REM COMMENT in a sheet written with EAC log compatibility on.
EAC_CUE_COMMENT = "ExactAudioCopy v1.8"


def cue_comment(*, eac_log_compatibility: bool) -> str:
    """The writer a sheet names in REM COMMENT."""
    if eac_log_compatibility:
        return EAC_CUE_COMMENT
    return f"OpenAudioCopy {version('openaudiocopy')}"


def cue_disc_id(layout: DiscLayout, album_tags: TagValues) -> str:
    """The album's CDDB disc ID, or the one its TOC gives."""
    for key, value in album_tags:
        if key == "CDDB_DISCID" and re.fullmatch(r"[0-9A-Fa-f]{8}", value):
            return value.upper()
    try:
        return f"{cddb_id(layout):08X}"
    except ValueError:
        # A TOC outside the CD address range has no CDDB identity.
        return ""


def _cue_tags(values: TagValues, *, include_text: bool) -> TagValues:
    if include_text:
        return values
    return tuple(pair for pair in values if pair[0] not in _TEXT_TAGS)


def _album_cue_tags(values: TagValues, *, include_text: bool) -> TagValues:
    """Album tags for EAC's header: one genre and the year of the first date.

    REM DISCID and REM COMMENT come from the sheet itself; an album comment
    stays in the audio files' tags.
    """
    tags = []
    genres = [value for key, value in values if key == "GENRE" and value]
    if genres:
        tags.append(("GENRE", genres[0]))
    dates = [value for key, value in values if key == "DATE"]
    year = re.match(r"\s*(\d{4})", dates[0]) if dates else None
    if year is not None and int(year[1]) > 0:
        tags.append(("DATE", year[1]))

    header = {"GENRE", "DATE", "CDDB_DISCID", "COMMENT"}
    tags.extend(pair for pair in values if pair[0] not in header)
    return _cue_tags(tuple(tags), include_text=include_text)


def _locate(
    files: tuple[AudioFile, ...], position: int, number: int
) -> CueIndex | None:
    for file in files:
        for span in file.spans:
            if span.source.start <= position < span.source.end:
                return CueIndex(
                    number=number,
                    filename=file.filename,
                    frame=SampleFramePosition(
                        span.file_start + position - span.source.start
                    ),
                )
    return None


def _check_pregap_coverage(files: tuple[AudioFile, ...], track: PlannedTrack) -> None:
    start = sector_position(track.source.pregap_start)
    end = sector_position(track.source.start)
    covered = sum(
        max(0, min(end, span.source.end) - max(start, span.source.start))
        for file in files
        for span in file.spans
    )
    if covered not in (0, end - start):
        raise ValueError(
            f"Track {track.source.number:02d} pregap is only partially exported; "
            "CUE export requires the whole pregap or its explicit omission"
        )


def _assumed_gap_warning(source: DiscTrack) -> str:
    if source.pregap_start < source.start:
        return (
            f"Track {source.number:02d}: its higher indices could not be "
            "determined; none are recorded"
        )
    return (
        f"Track {source.number:02d}: its gap and higher indices could "
        "not be determined; none are recorded"
    )


def _partial_first_pregap_warning(source: DiscTrack) -> str:
    # Every disc's first pregap begins at sector -150. A negative INDEX 00
    # after it is as far back as discovery could confirm the pregap.
    unconfirmed = source.pregap_start - MIN_CD_LBA
    return (
        f"Track {source.number:02d}: the first pregap could be confirmed only "
        f"from sector {source.pregap_start}; the {unconfirmed} sectors before "
        f"it, from sector {MIN_CD_LBA}, are not included"
    )


def _omitted_pregap(
    layout: DiscLayout, source: DiscTrack
) -> tuple[int, tuple[str, ...]]:
    """PREGAP sectors for an omitted pregap, and the warnings that explain it.

    PREGAP counts from sector zero, as EAC's first-track PREGAP does: the part
    of the first pregap before sector zero is left implicit, like the two
    seconds every disc has there.
    """
    start = max(source.pregap_start, 0)
    silence = source.start - start
    warnings = []
    if silence:
        warnings.append(
            f"Track {source.number:02d}: {silence} pregap sectors are omitted; "
            "PREGAP represents silence, not the original audio."
        )
    if source.pregap_start < 0 and source == layout.tracks[0]:
        warnings.append(
            f"Track {source.number:02d}: the {-source.pregap_start} pregap "
            "sectors before sector 0 are omitted and not described by PREGAP."
        )
    return silence, tuple(warnings)


def _cue_text(
    track: PlannedTrack, album: AlbumMetadata, album_tags: TagValues
) -> tuple[str, TagValues]:
    """The track's PERFORMER and tags for a sheet that writes every text field.

    An empty track field would override the album's in a CUE reader, so a
    track without its own performer or composer is given the album's.
    """
    tags = _cue_tags(track.tags, include_text=True)
    if track.composer:
        tags = edit_tag_fields(tags, {"COMPOSER": track.composer})
    if not tag_text(tags, "COMPOSER"):
        tags = tuple(pair for pair in tags if pair[0] != "COMPOSER") + tuple(
            pair for pair in album_tags if pair[0] == "COMPOSER" and pair[1]
        )
    return track.performer or album.performer, tags


def plan_cue(
    layout: DiscLayout,
    tracks: tuple[PlannedTrack, ...],
    files: tuple[AudioFile, ...],
    filename: str,
    album: AlbumMetadata,
    *,
    eac_noncompliant: bool = False,
    include_text: bool = True,
    album_tags: TagValues = (),
    comment: str = "",
    encoding: CueEncoding = CueEncoding.UTF8,
) -> CueSheet:
    cue_tracks = []
    warnings = []
    noncompliant = False
    for track in tracks:
        source = track.source
        if not source.pregap_known or not source.indices_complete:
            raise ValueError(
                f"Track {source.number:02d} needs complete gap/index discovery "
                "for CUE export"
            )
        _check_pregap_coverage(files, track)
        if source.gap_assumed:
            warnings.append(_assumed_gap_warning(source))
        data = assumed_data_boundary(layout, source)
        if data is not None:
            warnings.append(
                f"Track {source.number:02d}: the pregap of data track "
                f"{data.number:02d} was not measured; the track's end before it "
                "is assumed"
            )
        warnings.extend(
            f"Track {source.number:02d} INDEX {index.number:02d} is known to "
            "within one sector"
            for index in source.indices
            if index.approximate
        )
        indices = list(source.indices)
        if not any(index.number == 1 for index in indices):
            indices.append(TrackIndex(1, source.start))
        positions = []
        silence = 0
        for index in sorted(indices, key=lambda value: value.number):
            if index.number == 0 and index.position == source.start:
                continue
            location = _locate(files, sector_position(index.position), index.number)
            if location is None:
                if index.number != 0:
                    raise ValueError(
                        f"Track {source.number:02d} INDEX {index.number:02d} "
                        "is outside exported audio"
                    )
                silence, omitted = _omitted_pregap(layout, source)
                warnings.extend(omitted)
                continue
            if location.frame < 0 or location.frame % FRAMES_PER_SECTOR:
                raise ValueError(
                    "CUE indices must be nonnegative whole-sector file positions"
                )
            if (
                index.number == 0
                and source == layout.tracks[0]
                and MIN_CD_LBA < index.position < 0
            ):
                warnings.append(_partial_first_pregap_warning(source))
            positions.append(location)
        if len({position.filename for position in positions}) > 1:
            noncompliant = True
        flags = tuple(
            name
            for name, enabled in (
                ("PRE", source.pre_emphasis),
                ("DCP", source.copy_permitted),
            )
            if enabled
        )
        performer = ""
        tags = _cue_tags(track.tags, include_text=False)
        if include_text:
            performer, tags = _cue_text(track, album, album_tags)
        if source.emphasis.status.value in ("unknown", "conflict"):
            tags += (("PRE_EMPHASIS", source.emphasis.status.value),)

        cue_tracks.append(
            CueTrack(
                number=source.number,
                title=track.title if include_text else "",
                performer=performer,
                indices=tuple(positions),
                silence_pregap_sectors=silence,
                flags=flags,
                tags=tags,
            )
        )
    if noncompliant:
        warnings.insert(
            0,
            "EAC noncompliant CUE: a track's INDEX 00 and INDEX 01 "
            "refer to different files.",
        )
    session = layout.session_for(tracks[0].source)
    if len(layout.sessions) > 1 or len(tracks) != len(layout.tracks):
        warnings.append(
            f"Audio selection from session {session.number}; "
            "this CUE does not recreate data tracks or other sessions."
        )
    return CueSheet(
        filename=filename,
        session_number=session.number,
        album=album if include_text else AlbumMetadata(),
        tracks=tuple(cue_tracks),
        warnings=tuple(warnings),
        noncompliant=eac_noncompliant or noncompliant,
        tags=_album_cue_tags(album_tags, include_text=include_text),
        disc_id=cue_disc_id(layout, album_tags),
        comment=comment,
        complete_text=include_text,
        encoding=encoding,
    )
