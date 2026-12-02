"""Build one output mapping for extraction, CUE serialization and reporting."""

from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.naming import (
    DEFAULT_NAMING,
    DEFAULT_NAMING_METADATA,
    NamingMetadata,
    NamingSettings,
)
from openaudiocopy.core.models.normalization import (
    DEFAULT_NORMALIZATION,
    NormalizationSettings,
)
from openaudiocopy.core.models.output import (
    DEFAULT_CUE_METADATA,
    AlbumMetadata,
    AudioFile,
    CueEncoding,
    CueMetadataSettings,
    OutputLayout,
    OutputMode,
    OutputSpan,
)
from openaudiocopy.core.models.processing import FadeSettings, PcmProcessing
from openaudiocopy.core.models.tags import TagValues
from openaudiocopy.core.models.units import SampleFramePosition

from .cue import plan_cue
from .filenames import named_track
from .naming import album_values, component, cue_values, render
from .selection import index_ranges
from .track import PlannedTrack


def _groups(
    layout: DiscLayout, tracks: tuple[PlannedTrack, ...], mode: OutputMode
) -> tuple[tuple[PlannedTrack, ...], ...]:
    groups: list[list[PlannedTrack]] = []
    for track in tracks:
        if groups:
            previous = groups[-1][-1]
            if (
                layout.session_for(previous.source) == layout.session_for(track.source)
                and layout.tracks.index(track.source)
                == layout.tracks.index(previous.source) + 1
                and previous.audio.available == track.audio.available
                and (
                    mode == OutputMode.TRACKS
                    or previous.audio.output.end == track.audio.output.start
                )
            ):
                groups[-1].append(track)
                continue
        groups.append([track])
    return tuple(tuple(group) for group in groups)


def plan_output(
    layout: DiscLayout,
    tracks: tuple[PlannedTrack, ...],
    mode: OutputMode,
    create_cue: bool,
    album: AlbumMetadata,
    gaps: GapPolicy,
    naming: NamingSettings = DEFAULT_NAMING,
    metadata: NamingMetadata = DEFAULT_NAMING_METADATA,
    range_name: str = "Range",
    catalog: CatalogSettings | None = None,
    normalization: NormalizationSettings = DEFAULT_NORMALIZATION,
    trim_silence: bool = False,
    *,
    cue_metadata: CueMetadataSettings = DEFAULT_CUE_METADATA,
    album_tags: TagValues = (),
    cue_comment: str = "",
    cue_encoding: CueEncoding = CueEncoding.UTF8,
) -> OutputLayout:
    if not isinstance(mode, OutputMode) or type(create_cue) is not bool:
        raise ValueError("Unknown output arrangement")
    values = album_values(
        album, metadata, sum(t.kind == TrackKind.AUDIO for t in layout.tracks)
    )

    def track_name(track: PlannedTrack, index: int | None = None) -> str:
        display_number = (
            metadata.first_track + track.source.number - layout.tracks[0].number
        )
        return named_track(
            number=display_number,
            title=track.title,
            performer=track.performer or album.performer,
            composer=track.composer or metadata.composer,
            frames=track.frames,
            values=values,
            naming=naming,
            index=index,
        )

    processing = PcmProcessing(
        fades=catalog.processing.fades if catalog is not None else FadeSettings(),
        normalization=normalization,
        trim_silence=trim_silence,
    )
    if mode == OutputMode.RANGE:
        offset = 0
        spans = []
        for track in tracks:
            spans.append(
                OutputSpan(
                    track.source.number, track.audio.output, SampleFramePosition(offset)
                )
            )
            offset += track.frames
        file = AudioFile(
            component(range_name) + ".wav",
            layout.session_for(tracks[0].source).number,
            tuple(spans),
            processing=processing,
        )
        return OutputLayout(mode, (file,))

    if mode == OutputMode.INDICES:
        files = tuple(
            AudioFile(
                filename=track_name(track, index),
                session_number=layout.session_for(track.source).number,
                spans=(
                    OutputSpan(track.source.number, extent, SampleFramePosition(0)),
                ),
                index_number=index,
                processing=processing,
            )
            for track in tracks
            for index, extent in index_ranges(track.source, track.audio.output)
        )
        return OutputLayout(mode, files)

    groups = _groups(layout, tracks, mode)
    files = []
    cues = []
    for group_number, group in enumerate(groups, 1):
        session = layout.session_for(group[0].source)
        image_name = render(naming.image, values, naming)
        cue_name = render(naming.cue, cue_values(values), naming)
        if mode == OutputMode.IMAGE:
            spans = []
            offset = 0
            for track in group:
                spans.append(
                    OutputSpan(
                        track_number=track.source.number,
                        source=track.audio.output,
                        file_start=SampleFramePosition(offset),
                    )
                )
                offset += track.frames
            name = (
                image_name + ".wav"
                if len(groups) == 1
                else (
                    f"{image_name} {group_number:02d} - "
                    f"Session {session.number:02d}.wav"
                )
            )
            group_files = (
                AudioFile(
                    filename=name,
                    session_number=session.number,
                    spans=tuple(spans),
                    processing=processing,
                ),
            )
        else:
            group_files = tuple(
                AudioFile(
                    filename=track_name(track),
                    session_number=session.number,
                    processing=processing,
                    spans=(
                        OutputSpan(
                            track_number=track.source.number,
                            source=track.audio.output,
                            file_start=SampleFramePosition(0),
                        ),
                    ),
                )
                for track in group
            )
        files.extend(group_files)
        if create_cue or mode == OutputMode.IMAGE:
            name = (
                group_files[0].filename[:-4] + ".cue"
                if mode == OutputMode.IMAGE
                else (
                    cue_name + ".cue"
                    if len(groups) == 1
                    else (
                        f"{cue_name} {group_number:02d} - "
                        f"Session {session.number:02d}.cue"
                    )
                )
            )
            cues.append(
                plan_cue(
                    layout,
                    group,
                    group_files,
                    name,
                    album,
                    eac_noncompliant=mode == OutputMode.TRACKS
                    and gaps == GapPolicy.PREVIOUS,
                    include_text=cue_metadata.include_text,
                    album_tags=album_tags,
                    comment=cue_comment,
                    encoding=cue_encoding,
                )
            )
    return OutputLayout(mode=mode, files=tuple(files), cue_sheets=tuple(cues))
