"""Copy saved codec validation into repair records before replacing outputs."""

import copy
import hashlib
import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.outputs.manifest import album_manifest, album_rip, album_rips
from openaudiocopy.outputs.replacement import file_sha256

from .pcm_files import sync_directory
from .store import JobStore


@dataclass(frozen=True, slots=True)
class RepairRecords:
    report: Path
    manifest: Path
    # The extraction among the album manifest's rips that was repaired.
    job_id: str
    output_tasks: tuple[str | None, ...]

    def document(self) -> dict:
        """Freeze the album manifest, with the repair, while encoding is pending."""
        rips = album_rips(self.manifest.read_bytes())
        report = json.loads(self.report.read_text(encoding="utf-8"))
        if album_rip(rips, self.job_id).get("repair") != report:
            raise ValueError("Repair report and extraction manifest disagree")
        return {
            "report": str(self.report),
            "manifest": str(self.manifest),
            "job_id": self.job_id,
            "output_tasks": self.output_tasks,
            "template": rips,
        }


def _write_record(
    item: dict,
    content: dict,
    cancel: CancellationToken,
) -> None:
    path = Path(item["source"])
    data = (json.dumps(content, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    expected = hashlib.sha256(data).hexdigest()
    actual = file_sha256(path, cancel)

    # After a restart, a completed task may still need its validation results saved.
    # Otherwise only the unchanged, registered template may be replaced.
    if actual != expected:
        if actual != item["sha256"]:
            raise ValueError("Prepared repair record changed before completion")
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            sync_directory(path.parent)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    item["sha256"] = expected


def complete_repair_records(
    store: JobStore,
    document: dict,
    cancel: CancellationToken,
) -> None:
    records = document.get("records")
    if records is None:
        return
    rips = copy.deepcopy(records["template"])
    report = album_rip(rips, records["job_id"])["repair"]
    for output, identifier in zip(
        report["outputs"], records["output_tasks"], strict=True
    ):
        if identifier is None:
            continue
        validation = store.validation(identifier)
        if validation is None and not _unchecked(store, identifier):
            raise ValueError("Repaired output has no completed codec validation")
        output["validation"] = asdict(validation) if validation else None

    items = {item["source"]: item for item in document["items"]}
    _write_record(items[records["report"]], report, cancel)
    _write_record(items[records["manifest"]], album_manifest(rips), cancel)


def _unchecked(store: JobStore, identifier: str) -> bool:
    """A command-line encoder's file, which nothing decodes to check."""
    from openaudiocopy.core.models.encoding import CommandSettings

    return any(
        snapshot.identifier == identifier
        and isinstance(snapshot.request.preset.settings, CommandSettings)
        for snapshot in store.tasks(include_hidden=True)
    )
