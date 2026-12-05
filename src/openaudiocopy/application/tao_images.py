"""Inspect a WAV image, review silent sectors, and publish a corrected image."""

import hashlib
import os
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path, PureWindowsPath

from openaudiocopy.application.cue_sources import find_cue_sources
from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import CueDocument
from openaudiocopy.core.cue.parser import MAX_CUE_BYTES, parse_cue
from openaudiocopy.core.cue.tao import (
    GapCandidate,
    SilenceScan,
    candidate,
    interval,
    rewrite_cue,
    search_windows,
    validate_removals,
)
from openaudiocopy.core.disc_metadata.cdt import MAX_CDT_BYTES, parse_cdt
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.pcm.checksums import PcmChecksums, PcmDigest
from openaudiocopy.outputs.publication import publish_files
from openaudiocopy.outputs.wave import check_wave, write_wave


@dataclass(frozen=True, slots=True)
class TaoProgress:
    stage: str
    done: int
    total: int


Progress = Callable[[TaoProgress], None]


def _stage_progress(stage: str, total: int, notify: Progress) -> Callable[[int], None]:
    percent = -1

    def update(done: int) -> None:
        nonlocal percent
        value = done * 100 // max(1, total)
        if value != percent:
            notify(TaoProgress(stage, done, total))
            percent = value

    update(0)
    return update


@dataclass(frozen=True, slots=True)
class TaoReview:
    cue: Path
    cue_hash: str
    text: str
    document: CueDocument
    source: FileSource
    audio: PcmDigest
    candidates: tuple[GapCandidate, ...]
    warnings: tuple[str, ...]
    cdtext_path: Path | None = None
    cdtext_data: bytes | None = None


@dataclass(frozen=True, slots=True)
class TaoResult:
    files: tuple[Path, ...]
    before: PcmDigest
    after: PcmDigest
    removed: tuple[SampleRange, ...]
    notices: tuple[str, ...] = ()


@contextmanager
def _staging_directory(destination: Path, notices: list[str]) -> Iterator[Path]:
    temporary = tempfile.TemporaryDirectory(prefix=".oac-tao-", dir=destination)
    try:
        yield Path(temporary.name)
    finally:
        try:
            temporary.cleanup()
        except OSError as error:
            # Publication is already committed. A cleanup problem must not
            # describe successfully checked output as a failed save.
            notices.append(
                f"Could not remove temporary folder {temporary.name}: {error}"
            )


def _read(path: Path, maximum: int) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError(f"{path.name} exceeds the size limit")
    return data


def _relative_file(cue: Path, name: str) -> Path:
    if PureWindowsPath(name).drive and not Path(name).is_absolute():
        raise ValueError("The CUE refers to an unavailable Windows file path")
    return (cue.parent / name.replace("\\", "/")).resolve(strict=True)


def inspect_tao(
    cue: Path,
    cancel: CancellationToken,
    progress: Progress = lambda _value: None,
    *,
    encoding: str = "auto",
) -> TaoReview:
    cancel.check()
    cue = cue.resolve(strict=True)
    data = _read(cue, MAX_CUE_BYTES)
    document = parse_cue(data, encoding=encoding)
    if len(document.files) != 1:
        raise ValueError("Choose a CUE sheet for one WAV image")
    found = find_cue_sources(cue.parent, document.files, one_per_track=False)
    source_path = found.paths[document.files[0]]
    if source_path.suffix.lower() != ".wav":
        raise ValueError("TAO gap removal requires a 44.1 kHz, 16-bit stereo WAV image")
    source = FileSource.inspect(source_path, cancel)
    windows = search_windows(document, source.frames)
    scans = tuple(SilenceScan(window) for _, _, window in windows)
    metadata = read_file_metadata(source.path)
    notices = (*found.notices, *metadata.warnings)

    cdtext_path = None
    cdtext_data = None
    if document.cdtext_file is not None:
        cdtext_path = _relative_file(cue, document.cdtext_file)
        cdtext_data = _read(cdtext_path, MAX_CDT_BYTES)
        parsed = parse_cdt(cdtext_data, tuple(t.number for t in document.tracks))
        notices += parsed.issues

    codec = encoding
    if codec == "auto":
        codec = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    text = data.decode(codec)
    checksums = PcmChecksums()
    count = 0
    percent = -1

    def consume(pcm: bytes) -> None:
        nonlocal count, percent
        cancel.check()
        for scanner in scans:
            scanner.feed(count, pcm)
        checksums.update(pcm)
        count += len(pcm) // 4
        value = count * 100 // source.frames
        if value != percent:
            progress(TaoProgress("Scanning image", count, source.frames))
            percent = value

    source.stream((interval(0, source.frames),), cancel, consume)
    choices = []
    for (track, boundary, _window), scanner in zip(windows, scans, strict=True):
        choice = candidate(document, track, boundary, scanner)
        if choice.removal is not None:
            try:
                validate_removals(document, source.frames, (choice.removal,))
            except ValueError as error:
                choice = replace(choice, removal=None, reason=str(error))
        choices.append(choice)
    cancel.check()
    return TaoReview(
        cue=cue,
        cue_hash=hashlib.sha256(data).hexdigest(),
        text=text,
        document=document,
        source=source,
        audio=checksums.digest(),
        candidates=tuple(choices),
        warnings=notices,
        cdtext_path=cdtext_path,
        cdtext_data=cdtext_data,
    )


def selected_removals(
    review: TaoReview, tracks: tuple[int, ...]
) -> tuple[SampleRange, ...]:
    if not tracks or len(set(tracks)) != len(tracks):
        raise ValueError("Select at least one gap to remove")
    selected = []
    for track in tracks:
        choice = next((c for c in review.candidates if c.track == track), None)
        if choice is None or choice.removal is None:
            raise ValueError("The selected gap cannot be removed")
        selected.append(choice.removal)
    removals = tuple(sorted(selected, key=lambda r: r.start))
    validate_removals(review.document, review.source.frames, removals)
    return removals


def _check_inputs(review: TaoReview) -> None:
    review.source.check_identity()
    if hashlib.sha256(_read(review.cue, MAX_CUE_BYTES)).hexdigest() != review.cue_hash:
        raise ValueError("The CUE sheet changed; scan it again")
    if (
        review.cdtext_path is not None
        and _read(review.cdtext_path, MAX_CDT_BYTES) != review.cdtext_data
    ):
        raise ValueError("The CD-Text file changed; scan the CUE again")


def remove_tao_gaps(
    review: TaoReview,
    tracks: tuple[int, ...],
    destination: Path,
    cancel: CancellationToken,
    progress: Progress = lambda _value: None,
) -> TaoResult:
    cancel.check()
    removals = selected_removals(review, tracks)
    _check_inputs(review)
    destination = destination.resolve(strict=True)
    stem = review.cue.stem + "_corrected"
    wave_name = stem + ".wav"
    cue_name = stem + ".cue"
    cdt_name = stem + ".cdt" if review.cdtext_data is not None else None
    cue_data = rewrite_cue(review.text, wave_name, removals, cdtext_filename=cdt_name)

    notices: list[str] = []
    with _staging_directory(destination, notices) as staging:
        spool = staging / "audio.pcm"
        before = PcmChecksums()
        after = PcmChecksums()
        count = 0
        percent = -1

        with spool.open("xb") as output:

            def consume(pcm: bytes) -> None:
                nonlocal count, percent
                cancel.check()
                before.update(pcm)
                end = count + len(pcm) // 4
                position = count
                for removal in removals:
                    left = max(count, removal.start)
                    right = min(end, removal.end)
                    if left >= right:
                        continue
                    if any(pcm[(left - count) * 4 : (right - count) * 4]):
                        raise ValueError(
                            "A selected gap is no longer silent; scan it again"
                        )
                    retained = pcm[(position - count) * 4 : (left - count) * 4]
                    output.write(retained)
                    after.update(retained)
                    position = right
                retained = pcm[(position - count) * 4 :]
                output.write(retained)
                after.update(retained)
                count = end
                value = count * 100 // review.source.frames
                if value != percent:
                    progress(
                        TaoProgress(
                            "Removing selected gaps", count, review.source.frames
                        )
                    )
                    percent = value

            review.source.stream((interval(0, review.source.frames),), cancel, consume)
            output.flush()
            os.fsync(output.fileno())
        if before.digest() != review.audio:
            raise ValueError("The image changed; scan it again")
        digest = after.digest()
        if digest.frames != review.source.frames - sum(r.frames for r in removals):
            raise ValueError("Corrected image has an unexpected sample count")

        wave = staging / wave_name
        write_wave(
            spool,
            wave,
            digest,
            cancel,
            _stage_progress("Writing WAV", digest.frames, progress),
        )
        check_wave(
            wave,
            digest,
            cancel,
            _stage_progress("Checking WAV", digest.frames, progress),
        )
        cue = staging / cue_name
        cue.write_bytes(cue_data)
        files = [(wave, destination / wave_name), (cue, destination / cue_name)]
        if cdt_name is not None and review.cdtext_data is not None:
            cdt = staging / cdt_name
            cdt.write_bytes(review.cdtext_data)
            files.append((cdt, destination / cdt_name))
        _check_inputs(review)
        published = publish_files(tuple(files), cancel)

    return TaoResult(published, review.audio, digest, removals, tuple(notices))
