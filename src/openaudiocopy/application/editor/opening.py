"""Offer import conversion before decoding an unsupported format for editing."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.audiofiles.native_pcm import NativePcmFile
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.loudness.tags import remove_gain
from openaudiocopy.core.models.emphasis import EmphasisRegion, merge_regions
from openaudiocopy.core.models.pcm import CD_PCM, UnsupportedPcmFormat
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.emphasis_tags import (
    EMPHASIS_FIELDS,
    regions_from_tags,
    with_emphasis,
)

from .document import AudioDocument
from .files import Progress, open_document
from .storage import DEFAULT_WORKING_BYTES, PcmStorage


@dataclass(frozen=True, slots=True)
class ConversionOffer:
    source: NativePcmFile

    def convert_selection(self, selection: SampleRange) -> SampleRange:
        from openaudiocopy.core.pcm.conversion import converted_frames

        # Validate source positions before rounding. An out-of-range endpoint
        # can round down to a valid output position when reducing the sample rate.
        if not 0 <= selection.start <= selection.end <= self.source.frames:
            raise ValueError("The requested range is outside this file")

        rate = self.source.format.sample_rate
        converted = SampleRange(
            SampleFramePosition(converted_frames(selection.start, rate)),
            SampleFramePosition(converted_frames(selection.end, rate)),
        )
        if selection.frames and not converted.frames:
            raise ValueError("The requested range is shorter than one converted sample")
        return converted


def prepare_open(
    path: Path,
    cancel: CancellationToken,
    progress: Progress | None = None,
    *,
    working_directory: Path | None = None,
) -> AudioDocument | ConversionOffer:
    try:
        return open_document(
            path, cancel, progress, working_directory=working_directory
        )
    except UnsupportedPcmFormat:
        from openaudiocopy.core.pcm.conversion import validate_import_format

        cancel.check()
        source = NativePcmFile.inspect(path)
        validate_import_format(source.format)
        cancel.check()
        return ConversionOffer(source)


def convert_document(
    offer: ConversionOffer,
    cancel: CancellationToken,
    progress: Progress | None = None,
    *,
    working_directory: Path | None = None,
    maximum_bytes: int = DEFAULT_WORKING_BYTES,
) -> AudioDocument:
    from openaudiocopy.core.pcm.conversion import (
        CdPcmConverter,
        converted_frames,
        validate_import_format,
    )

    source = offer.source
    cancel.check()
    source.check_identity()
    validate_import_format(source.format)
    frames = converted_frames(source.frames, source.format.sample_rate)
    if frames * CD_PCM.frame_bytes > maximum_bytes:
        raise ValueError(
            "The converted audio exceeds the editor's working storage limit"
        )
    if not frames:
        raise ValueError("The source is too short to convert to CD quality")

    metadata = read_file_metadata(source.path)
    regions = ()
    if any(name.upper() in EMPHASIS_FIELDS for name, _ in metadata.tags.values):
        original = regions_from_tags(metadata.tags, source.frames)
        mapped = []
        for region in original:
            start = converted_frames(region.start, source.format.sample_rate)
            end = converted_frames(region.end, source.format.sample_rate)
            if start < end:
                mapped.append(EmphasisRegion(start, end, region.status))
        regions = merge_regions(tuple(mapped))
    tags = remove_gain(metadata.tags)
    tags = replace(
        tags,
        values=tuple(
            pair for pair in tags.values if pair[0].upper() not in EMPHASIS_FIELDS
        ),
    )
    tags = with_emphasis(tags, regions)
    source.check_identity()
    storage = PcmStorage(working_directory, maximum_bytes)
    clipped = 0

    def produce(consume: Callable[[bytes], None]) -> None:
        nonlocal clipped
        converter = CdPcmConverter(source.format, source.frames, cancel, consume)

        def accept(block: bytes) -> None:
            converter.write(block)
            if progress:
                progress("Converting to CD quality", converter.received, source.frames)

        source.stream(cancel, accept)
        converter.finish()
        clipped = converter.clipped_samples

    snapshot = storage.append_stream(produce, frames, cancel)
    source.check_identity()
    cancel.check()
    snapshot = replace(snapshot, emphasis=regions)
    warnings = metadata.warnings
    if clipped:
        warnings += (f"Conversion clipped {clipped:,} samples at full scale.",)
    document = AudioDocument(
        storage,
        snapshot,
        replace(metadata, tags=tags, warnings=warnings),
        unsaved=True,
        protected_source=source.path,
    )
    return document
