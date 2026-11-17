"""Copy saved codec validation into repair records before replacing outputs."""

import copy
import hashlib
import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.outputs.replacement import file_sha256

from .pcm_files import file_identity, sync_directory
from .store import JobStore


@dataclass(frozen=True, slots=True)
class RepairRecords:
    report: Path
    manifest: Path
    output_tasks: tuple[str | None, ...]

    def document(self) -> dict:
        """Freeze one manifest, including its repair, while encoding is pending."""
        manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
        report = json.loads(self.report.read_text(encoding="utf-8"))
        if manifest["repair"] != report:
            raise ValueError("Repair report and extraction manifest disagree")
        return {
            "report": str(self.report),
            "manifest": str(self.manifest),
            "output_tasks": self.output_tasks,
            "template": manifest,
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
        if file_identity(path) != item["identity"] or actual != item["sha256"]:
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
    item["identity"] = file_identity(path)
    item["sha256"] = expected


def complete_repair_records(
    store: JobStore,
    document: dict,
    cancel: CancellationToken,
) -> None:
    records = document.get("records")
    if records is None:
        return
    manifest = copy.deepcopy(records["template"])
    report = manifest["repair"]
    for output, identifier in zip(
        report["outputs"], records["output_tasks"], strict=True
    ):
        if identifier is None:
            continue
        validation = store.validation(identifier)
        if validation is None:
            raise ValueError("Repaired output has no completed codec validation")
        output["validation"] = asdict(validation)

    items = {item["source"]: item for item in document["items"]}
    _write_record(items[records["report"]], report, cancel)
    _write_record(items[records["manifest"]], manifest, cancel)
