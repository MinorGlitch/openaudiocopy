"""Resolve a CUE or a confirmed contiguous track set into disc-addressed files."""

import hashlib
from dataclasses import replace
from pathlib import Path, PureWindowsPath

from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.cue.parser import MAX_CUE_BYTES, parse_cue
from openaudiocopy.core.cue.planning import plan_split
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.formats import format_for_path
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.outputs.replacement import file_sha256

from .model import Progress, RipFile, RipInput, RipPlan


def prepare_rip(
    request: RipInput,
    cancel: CancellationToken,
    progress: Progress = lambda *_: None,
) -> RipPlan:
    cancel.check()
    paths = tuple(path.resolve(strict=True) for path in request.paths)
    request = replace(request, paths=paths)
    cue_hash = None
    document = None
    if request.is_cue:
        with paths[0].open("rb") as stream:
            data = stream.read(MAX_CUE_BYTES + 1)
        cue_hash = hashlib.sha256(data).hexdigest()
        document = parse_cue(data, encoding=request.cue_encoding)
        if any(
            t.postgap or (i > 0 and t.pregap) for i, t in enumerate(document.tracks)
        ):
            raise ValueError(
                "The CUE declares gaps that are not stored in the audio files. "
                "Complete gap audio is required for album verification."
            )
        sources = []
        for name in document.files:
            if PureWindowsPath(name).drive and not Path(name).is_absolute():
                raise ValueError(f"CUE uses an unavailable Windows path: {name}")
            sources.append(
                (paths[0].parent / name.replace("\\", "/")).resolve(strict=True)
            )
        paths = tuple(sources)
    elif not request.tracks_confirmed:
        raise ValueError(
            "Confirm the track order and that every file starts at INDEX 01, "
            "with gaps appended to the preceding track."
        )

    files = []
    position = request.first_sector * 588
    identities = set()
    for index, path in enumerate(paths):
        cancel.check()
        if not format_for_path(path).lossless:
            raise ValueError("Verification requires lossless WAV, FLAC or ALAC files")
        progress(f"Checking {path.name}", index, len(paths))
        source = FileSource.inspect(path, cancel)
        if source.frames <= 0 or source.frames % 588:
            raise ValueError(f"Audio length is not a whole CD sector: {path.name}")
        if source.identity[:2] in identities:
            raise ValueError("The same audio file is referenced more than once")
        identities.add(source.identity[:2])
        digest = file_sha256(source.path, cancel)
        source.check_identity()
        files.append(RipFile(source, position, digest))
        position += source.frames

    if document is not None:
        # The splitting planner already validates file-local indices, including
        # EAC's INDEX 00 in the preceding FILE in noncompliant CUE sheets.
        timeline = plan_split(
            document,
            {
                name: f.source.frames
                for name, f in zip(document.files, files, strict=True)
            },
            SplitMode.WITH_GAPS,
        )
        offsets = {
            item.filename: item.timeline.start + request.first_sector * 588
            for item in timeline.sources
        }
        indices = tuple(
            tuple(
                TrackIndex(
                    i.number, SectorAddress((offsets[i.filename] + i.frame) // 588)
                )
                for i in t.indices
            )
            for t in document.tracks
        )
        numbers = tuple(t.number for t in document.tracks)
        if numbers != tuple(range(1, len(numbers) + 1)):
            raise ValueError("Verification needs every track, starting with track 1")
        starts = tuple(
            next(i.position for i in items if i.number == 1) for items in indices
        )
    else:
        starts = tuple(SectorAddress(f.start // 588) for f in files)
        indices = tuple((TrackIndex(1, start),) for start in starts)

    end = SectorAddress(position // 588)
    tracks = tuple(
        DiscTrack(
            number=i + 1,
            start=start,
            end=starts[i + 1] if i + 1 < len(starts) else end,
            indices=indices[i],
        )
        for i, start in enumerate(starts)
    )
    layout = DiscLayout("saved-rip", tracks, end)
    plan = RipPlan(request, layout, tuple(files), cue_hash)
    validate_sources(plan, cancel)
    return plan


def validate_sources(plan: RipPlan, cancel: CancellationToken) -> None:
    for file in plan.files:
        cancel.check()
        file.source.check_identity()
        if file_sha256(file.source.path, cancel) != file.sha256:
            raise ValueError(f"Audio changed since review: {file.source.path.name}")
    if (
        plan.cue_sha256 is not None
        and file_sha256(plan.request.paths[0], cancel) != plan.cue_sha256
    ):
        raise ValueError("CUE sheet changed since review")
