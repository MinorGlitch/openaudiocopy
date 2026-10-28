"""Map CUE-local indices to immutable file slices, without optical-drive state."""

from dataclasses import dataclass

from openaudiocopy.core.models.naming import (
    DEFAULT_NAMING,
    DEFAULT_NAMING_METADATA,
    NamingMetadata,
    NamingSettings,
)
from openaudiocopy.core.models.output import (
    AudioFile,
    OutputLayout,
    OutputMode,
    OutputSpan,
)
from openaudiocopy.core.models.processing import PcmProcessing
from openaudiocopy.core.models.tags import tag_text
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.planning.filenames import named_track
from openaudiocopy.core.planning.naming import album_values

from .model import CueDocument, SplitMode


@dataclass(frozen=True, slots=True)
class SourceExtent:
    filename: str
    timeline: SampleRange


@dataclass(frozen=True, slots=True)
class AudioSlice:
    filename: str
    region: SampleRange


@dataclass(frozen=True, slots=True)
class SplitFile:
    output: AudioFile
    pieces: tuple[AudioSlice, ...]


@dataclass(frozen=True, slots=True)
class SplitLayout:
    files: tuple[SplitFile, ...]
    sources: tuple[SourceExtent, ...]
    output: OutputLayout


def plan_split(
    document: CueDocument,
    sizes: dict[str, int],
    mode: SplitMode,
    *,
    naming: NamingSettings = DEFAULT_NAMING,
    metadata: NamingMetadata = DEFAULT_NAMING_METADATA,
    processing: PcmProcessing | None = None,
) -> SplitLayout:
    if not isinstance(mode, SplitMode):
        raise ValueError("Unknown CUE splitting mode")
    processing = processing or PcmProcessing()
    sources = []
    offsets = {}
    end = 0
    for filename in document.files:
        count = sizes[filename]
        if type(count) is not int or count <= 0:
            raise ValueError(f"CUE source contains no audio: {filename}")
        offsets[filename] = end
        sources.append(
            SourceExtent(
                filename,
                SampleRange(SampleFramePosition(end), SampleFramePosition(end + count)),
            )
        )
        end += count

    tracks = []
    previous = -1
    for track in document.tracks:
        indices = []
        for index in track.indices:
            if index.frame > sizes[index.filename] or (
                index.number != 0 and index.frame == sizes[index.filename]
            ):
                raise ValueError(
                    f"Track {track.number:02d} INDEX {index.number:02d} "
                    f"exceeds {index.filename}"
                )
            position = offsets[index.filename] + index.frame
            if position < previous or (
                indices and position == previous and index.number != 1
            ):
                raise ValueError("CUE indices overlap or go backwards across files")
            previous = position
            indices.append((index.number, position))
        tracks.append(tuple(indices))

    values = album_values(document.album, metadata, len(tracks))
    files = []
    names = set()
    for ordinal, (track, indices) in enumerate(
        zip(document.tracks, tracks, strict=True)
    ):
        present = {key for key, _ in track.tags}
        title = track.title
        if "TITLE" not in present and not title:
            title = f"Track {track.number:02d}"

        # Album display and naming metadata can include the first track's
        # overrides. Only shared document tags can supply inherited values.
        performer = track.performer
        if "ARTIST" not in present and not performer:
            performer = tag_text(document.tags, "ALBUMARTIST")
        composer = track.composer
        if "COMPOSER" not in present and not composer:
            composer = tag_text(document.tags, "COMPOSER")

        following = tracks[ordinal + 1] if ordinal + 1 < len(tracks) else ()
        next_start = following[0][1] if following else end
        index_one = next(pos for number, pos in indices if number == 1)
        if mode == SplitMode.INDICES:
            intervals = [
                (number, pos, indices[i + 1][1] if i + 1 < len(indices) else next_start)
                for i, (number, pos) in enumerate(indices)
            ]
        else:
            start = indices[0][1] if mode == SplitMode.CORRECTED else index_one
            stop = (
                next(pos for number, pos in following if number == 1)
                if following and mode == SplitMode.WITH_GAPS
                else next_start
            )
            intervals = [(None, start, stop)]
        for index, start, stop in intervals:
            if start == stop and index == 0:
                continue  # INDEX 00 equal to INDEX 01 declares no stored pregap.
            if stop <= start:
                raise ValueError(
                    f"Track {track.number:02d} has no audio in this splitting mode"
                )
            filename = named_track(
                number=track.number,
                title=title,
                performer=performer,
                composer=composer,
                frames=stop - start,
                values=values,
                naming=naming,
                index=index,
            )
            if filename.casefold() in names:
                raise ValueError(f"Naming scheme produces duplicate output: {filename}")
            names.add(filename.casefold())
            output = AudioFile(
                filename=filename,
                session_number=1,
                spans=(
                    OutputSpan(
                        track.number,
                        SampleRange(
                            SampleFramePosition(start), SampleFramePosition(stop)
                        ),
                        SampleFramePosition(0),
                    ),
                ),
                index_number=index,
                processing=processing,
            )
            pieces = tuple(
                AudioSlice(
                    source.filename,
                    SampleRange(
                        SampleFramePosition(
                            max(start, source.timeline.start) - source.timeline.start
                        ),
                        SampleFramePosition(
                            min(stop, source.timeline.end) - source.timeline.start
                        ),
                    ),
                )
                for source in sources
                if source.timeline.start < stop and start < source.timeline.end
            )
            files.append(SplitFile(output, pieces))
    output_mode = OutputMode.INDICES if mode == SplitMode.INDICES else OutputMode.TRACKS
    output = OutputLayout(output_mode, tuple(item.output for item in files))
    return SplitLayout(tuple(files), tuple(sources), output)
