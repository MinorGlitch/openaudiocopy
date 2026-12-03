"""Map checked working outputs to the requested folder and prepare final reports."""

import hashlib
from dataclasses import replace
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobResult, PresetLog
from openaudiocopy.core.planning.output_paths import base_directory
from openaudiocopy.outputs.logfile import decode_report, extend_report
from openaudiocopy.outputs.manifest import (
    album_manifest_bytes,
    album_rips,
    manifest_document,
)
from openaudiocopy.outputs.replacement import Replacement
from openaudiocopy.outputs.report import preset_report_text, result_text
from openaudiocopy.outputs.workspace import JobWorkspace

from .model import ExtractionTask


def _existing(path: Path, cancel: CancellationToken) -> bytes | None:
    """Read a report file that earlier rips of the folder may have left."""
    cancel.check()
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise FileExistsError(f"Output already exists: {path}")
    if not path.exists():
        return None
    return path.read_bytes()


def _appendable(data: bytes | None) -> bool:
    """Whether an existing log can take another report, as UTF-16 text."""
    if not data:
        return True
    try:
        decode_report(data)
    except ValueError:
        return False
    return True


def _numbered_log(path: Path, taken: set[Path]) -> Path:
    """A free name beside a log that cannot be appended to."""
    number = 1
    while True:
        candidate = path.with_name(f"{path.stem} ({number}){path.suffix}")
        if candidate not in taken and not (
            candidate.exists() or candidate.is_symlink()
        ):
            return candidate
        number += 1


def _log_destinations(
    result: JobResult, cancel: CancellationToken
) -> tuple[JobResult, dict[Path, bytes | None]]:
    """Keep each log's name, or number it when its file is not UTF-16 text.

    EAC appends to whatever file has the log's name. OpenAudioCopy never
    fails a finished rip over a log it cannot read: it writes a numbered log
    beside it and records that in the manifest.
    """
    earlier: dict[Path, bytes | None] = {}
    unappendable: list[Path] = []

    def choose(path: Path) -> Path:
        data = _existing(path, cancel)
        if _appendable(data):
            earlier[path] = data
            return path
        unappendable.append(path)
        numbered = _numbered_log(path, set(earlier))
        earlier[numbered] = None
        return numbered

    # Reports of one folder share its log, numbered or not.
    chosen: dict[Path, Path] = {}

    def destination(path: Path) -> Path:
        if path not in chosen:
            chosen[path] = choose(path)
        return chosen[path]

    log_path = destination(result.log_path) if result.log_path is not None else None
    preset_logs = tuple(
        replace(log, path=destination(log.path)) for log in result.preset_logs
    )
    result = replace(
        result,
        log_path=log_path,
        preset_logs=preset_logs,
        unappendable_logs=tuple(unappendable),
    )
    return result, earlier


def prepare_publication(
    task: ExtractionTask, cancel: CancellationToken
) -> tuple[JobResult, tuple[Replacement, ...], Path]:
    current = task.current
    assert current is not None and current.directory is not None
    target = task.plan.output_directory
    # Output sets may lie in other folders than the album's; every folder is
    # moved from the working copy of the chosen folder to the chosen folder.
    working = base_directory(current.directory, task.plan.album_folder)
    root = task.plan.destination
    expected = dict(task.published)

    def mapped(path: Path) -> Path:
        if path.is_relative_to(working):
            return root / path.relative_to(working)
        if path.is_relative_to(root):
            return path
        raise ValueError("Output is outside the extraction directories")

    outputs = {item.path: item for item in task.result.outputs} if task.result else {}
    outputs.update(
        (mapped(item.path), replace(item, path=mapped(item.path)))
        for item in current.outputs
    )
    cues = tuple(
        dict.fromkeys(
            (
                *(task.result.cue_sheets if task.result else ()),
                *(mapped(path) for path in current.cue_sheets),
            )
        )
    )
    playlists = tuple(
        dict.fromkeys(
            (
                *(task.result.playlists if task.result else ()),
                *(mapped(path) for path in current.playlists),
            )
        )
    )
    covers = tuple(
        dict.fromkeys(
            (
                *(task.result.cover_images if task.result else ()),
                *(mapped(path) for path in current.cover_images),
            )
        )
    )
    files = {mapped(item.path): item.path for item in current.outputs}
    files.update((mapped(path), path) for path in current.cover_images)
    files.update((mapped(path), path) for path in current.cue_sheets)
    files.update((mapped(path), path) for path in current.playlists)
    repair = current.repair_audio
    if repair is not None:
        repair_path = mapped(repair.path)
        files[repair_path] = repair.path
        repair = replace(repair, path=repair_path)
    encodings = (
        {item.path: item for item in task.result.encodings} if task.result else {}
    )
    encodings.update(
        (mapped(item.path), replace(item, path=mapped(item.path)))
        for item in current.encodings
    )
    complete = current.phase == JobPhase.COMPLETED
    result = replace(
        current,
        directory=target,
        tracks=tuple(
            replace(t, output=mapped(t.output) if t.output else None)
            for t in current.tracks
        ),
        outputs=tuple(outputs.values()),
        cue_sheets=cues,
        playlists=playlists,
        cover_images=covers,
        encodings=tuple(encodings.values()),
        encoding_tasks=() if complete else current.encoding_tasks,
        retained_audio=() if complete else current.retained_audio,
        repair_audio=repair,
        output_errors=tuple(
            replace(error, path=mapped(error.path)) for error in current.output_errors
        ),
        log_path=JobWorkspace(task.plan).log_path if task.plan.write_report else None,
        preset_logs=tuple(
            PresetLog(preset.identifier, path)
            for preset, path in JobWorkspace(task.plan).preset_log_paths
        )
        if task.plan.write_report
        else (),
    )
    result, earlier_logs = _log_destinations(result, cancel)
    commit = task.working / f"publication-{task.attempt}"
    commit.mkdir(exist_ok=True)

    # The album's log and manifest take every rip of the folder, as EAC adds
    # each report to the log that is already there.
    manifest_path = target / task.plan.manifest_filename
    earlier_manifest = _existing(manifest_path, cancel)
    rips = [
        rip
        for rip in album_rips(earlier_manifest)
        if rip.get("plan", {}).get("job_id") != task.identifier
    ]
    rips.append(manifest_document(task.plan, result))
    manifest = commit / "result.json"
    manifest.write_bytes(album_manifest_bytes(rips))
    files[manifest_path] = manifest
    if earlier_manifest is not None:
        expected[manifest_path] = hashlib.sha256(earlier_manifest).hexdigest()

    # One report per output set, each naming its own files, as EAC writes a
    # separate report for its secondary encoder. Reports of one folder are
    # appended to its log in turn, each with its own checksum.
    reports: dict[Path, list[str]] = {}
    if result.log_path is not None:
        reports[result.log_path] = [result_text(result)]
    presets = {preset.identifier: preset for preset in task.plan.encodings}
    for preset_log in result.preset_logs:
        text = preset_report_text(result, presets[preset_log.preset])
        reports.setdefault(preset_log.path, []).append(text)
    for index, (path, texts) in enumerate(reports.items()):
        earlier_log = earlier_logs[path]
        data = earlier_log or b""
        for text in texts:
            data = extend_report(data, text, separate=True)
        log = commit / f"result-{index}.log"
        log.write_bytes(data)
        files[path] = log
        if earlier_log is not None:
            expected[path] = hashlib.sha256(earlier_log).hexdigest()

    replacements = []
    for destination, source in files.items():
        cancel.check()
        if source == destination:
            continue
        if not destination.parent.resolve().is_relative_to(root.resolve()):
            raise ValueError("Extraction output folder was redirected")
        destination.parent.mkdir(parents=True, exist_ok=True)
        replacements.append(Replacement(source, destination, expected.get(destination)))
    return result, tuple(replacements), commit
