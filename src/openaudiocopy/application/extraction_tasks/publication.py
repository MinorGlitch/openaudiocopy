"""Map checked working outputs to the requested folder and prepare final reports."""

import hashlib
from dataclasses import replace
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.outputs.logfile import extend_report
from openaudiocopy.outputs.manifest import (
    album_manifest_bytes,
    album_rips,
    manifest_document,
)
from openaudiocopy.outputs.replacement import Replacement
from openaudiocopy.outputs.report import result_text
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


def prepare_publication(
    task: ExtractionTask, cancel: CancellationToken
) -> tuple[JobResult, tuple[Replacement, ...], Path]:
    current = task.current
    assert current is not None and current.directory is not None
    target = task.plan.output_directory
    expected = dict(task.published)

    def mapped(path: Path) -> Path:
        if path.is_relative_to(current.directory):
            return target / path.relative_to(current.directory)
        if path.is_relative_to(target):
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
    files = {mapped(item.path): item.path for item in current.outputs}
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
        encodings=tuple(encodings.values()),
        encoding_tasks=() if complete else current.encoding_tasks,
        retained_audio=() if complete else current.retained_audio,
        repair_audio=repair,
        log_path=JobWorkspace(task.plan).log_path if task.plan.write_report else None,
    )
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

    if result.log_path is not None:
        earlier_log = _existing(result.log_path, cancel)
        log = commit / "result.log"
        log.write_bytes(
            extend_report(earlier_log or b"", result_text(result), separate=True)
        )
        files[result.log_path] = log
        if earlier_log is not None:
            expected[result.log_path] = hashlib.sha256(earlier_log).hexdigest()

    replacements = []
    for destination, source in files.items():
        cancel.check()
        if source == destination:
            continue
        if not destination.parent.resolve().is_relative_to(target.resolve()):
            raise ValueError("Extraction output folder was redirected")
        destination.parent.mkdir(parents=True, exist_ok=True)
        replacements.append(Replacement(source, destination, expected.get(destination)))
    return result, tuple(replacements), commit
