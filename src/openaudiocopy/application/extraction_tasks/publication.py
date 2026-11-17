"""Map checked working outputs to the requested folder and prepare final reports."""

import json
from dataclasses import replace
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.outputs.manifest import manifest_document
from openaudiocopy.outputs.replacement import Replacement, file_sha256
from openaudiocopy.outputs.report import result_text, save_report
from openaudiocopy.outputs.workspace import JobWorkspace

from .model import ExtractionTask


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
    complete = current.phase == JobPhase.COMPLETED or any(
        item.completed for item in current.database_recovery
    )
    saved = current.saved_audio
    if complete:
        saved = None
    elif saved is not None:
        audio_paths = set(outputs) | set(cues) | set(playlists)
        hashes = {path: expected[path] for path in audio_paths if path in expected}
        hashes.update(
            (path, file_sha256(source, cancel))
            for path, source in files.items()
            if path in audio_paths
        )
        saved = replace(saved, output_hashes=tuple(hashes.items()))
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
        saved_audio=saved,
        log_path=JobWorkspace(task.plan).log_path if task.plan.write_report else None,
    )
    commit = task.working / f"publication-{task.attempt}"
    commit.mkdir(exist_ok=True)
    manifest = commit / "result.json"
    manifest.write_text(
        json.dumps(
            manifest_document(task.plan, result),
            indent=2,
            ensure_ascii=False,
            default=str,
        )
        + "\n",
        encoding="utf-8",
    )
    files[target / task.plan.manifest_filename] = manifest
    if result.log_path is not None:
        log = commit / "result.log"
        save_report(log, result_text(result), overwrite=True)
        files[result.log_path] = log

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
