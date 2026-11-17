"""One post-verification correction step shared by every output codec."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.loudness.tags import remove_gain
from openaudiocopy.core.models.emphasis import (
    Emphasis,
    EmphasisRegion,
    validate_regions,
)
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.output import CueSheet
from openaudiocopy.core.pcm.checksums import PcmChecksums, PcmDigest
from openaudiocopy.core.pcm.emphasis import EmphasisProcessor
from openaudiocopy.core.pcm.emphasis_tags import corrected_regions, with_emphasis

from .model import EncodingRequest, EncodingStatus


def output_tags(request: EncodingRequest) -> AudioTags:
    regions = request.emphasis
    validate_regions(regions, request.source.digest.frames)
    if request.preset.deemphasis:
        if not regions or any(
            r.status in (Emphasis.UNKNOWN, Emphasis.CONFLICT) for r in regions
        ):
            raise ValueError(
                "Resolve pre-emphasis for this audio before exporting a corrected copy"
            )
        regions = corrected_regions(regions)
    tags = with_emphasis(request.tags, regions)
    if request.preset.deemphasis and any(
        r.status == Emphasis.PRESENT for r in request.emphasis
    ):
        tags = remove_gain(tags)
    return tags


def corrected_cue(sheet: CueSheet) -> CueSheet:
    return replace(
        sheet,
        tracks=tuple(
            replace(
                track,
                flags=tuple(flag for flag in track.flags if flag != "PRE"),
                tags=with_emphasis(
                    AudioTags(track.tags), (EmphasisRegion(0, 1, Emphasis.CORRECTED),)
                ).values,
            )
            if "PRE" in track.flags
            else track
            for track in sheet.tracks
        ),
    )


def render_correction(
    source: Path,
    request: EncodingRequest,
    directory: Path,
    cancel: CancellationToken,
    progress: Callable[[str, int], None],
) -> tuple[Path, PcmDigest, bool]:
    output_tags(request)
    applied = request.preset.deemphasis and any(
        r.status == Emphasis.PRESENT for r in request.emphasis
    )
    if not applied:
        return source, request.source.digest, False

    target = directory / "deemphasized.pcm"
    processor = EmphasisProcessor(
        request.emphasis, request.source.digest.frames, cancel
    )
    digest = PcmChecksums()
    with source.open("rb") as original, target.open("xb") as output:
        while pcm := original.read(65536):
            cancel.check()
            rendered = processor.process(pcm)
            if output.write(rendered) != len(rendered):
                raise OSError("Short corrected PCM write")
            digest.update(rendered)
            progress(EncodingStatus.PROCESSING, digest.digest().frames)
        processor.finish()
    return target, digest.digest(), True
