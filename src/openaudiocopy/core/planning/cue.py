"""Map discovered disc indices into the actual output files, never guessed gaps."""

from openaudiocopy.core.models.disc import DiscLayout, TrackIndex
from openaudiocopy.core.models.output import (
    AlbumMetadata,
    AudioFile,
    CueIndex,
    CueSheet,
    CueTrack,
)
from openaudiocopy.core.models.tags import TagValues, edit_tag_fields
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFramePosition,
    sector_position,
)

from .data_boundary import assumed_data_boundary
from .track import PlannedTrack

_TEXT_TAGS = frozenset({"TITLE", "ARTIST", "ALBUM", "ALBUMARTIST", "COMPOSER"})


def _cue_tags(values: TagValues, *, include_text: bool) -> TagValues:
    if include_text:
        return values
    return tuple(pair for pair in values if pair[0] not in _TEXT_TAGS)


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
            warnings.append(
                f"Track {source.number:02d}: its gap and higher indices could "
                "not be determined; none are recorded"
            )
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
                silence = source.start - source.pregap_start
                warnings.append(
                    f"Track {source.number:02d}: {silence} pregap sectors are omitted; "
                    "PREGAP represents silence, not the original audio."
                )
                continue
            if location.frame < 0 or location.frame % FRAMES_PER_SECTOR:
                raise ValueError(
                    "CUE indices must be nonnegative whole-sector file positions"
                )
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
        tags = _cue_tags(track.tags, include_text=include_text)
        if source.emphasis.status.value in ("unknown", "conflict"):
            tags += (("PRE_EMPHASIS", source.emphasis.status.value),)
        if include_text and track.composer:
            tags = edit_tag_fields(tags, {"COMPOSER": track.composer})

        cue_tracks.append(
            CueTrack(
                number=source.number,
                title=track.title if include_text else "",
                performer=track.performer if include_text else "",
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
        tags=_cue_tags(album_tags, include_text=include_text),
    )
