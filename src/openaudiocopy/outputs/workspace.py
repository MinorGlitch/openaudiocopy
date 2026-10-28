"""Job-owned staging and publication. Existing user output is never overwritten."""

import hashlib
import json
import os
import shutil
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.planning.plan import ExtractionPlan

from .publication import publish_files
from .report import result_text, save_report
from .report_paths import ReportPaths


class JobWorkspace:
    def __init__(self, plan: ExtractionPlan) -> None:
        self.plan = plan
        self.directory = plan.output_directory
        self.staging = self.directory / (
            f".work-{plan.job_id}" if plan.output_mode == OutputMode.RANGE else ".work"
        )
        self.created = False
        self._manifest_owned = False

    @property
    def log_path(self) -> Path:
        name = (
            f"{self.plan.range_name}.log"
            if self.plan.output_mode == OutputMode.RANGE
            else f"OpenAudioCopy-{self.plan.job_id}.log"
        )
        return self.directory / name

    def write_log(self, result: JobResult) -> None:
        save_report(self.log_path, result_text(result), overwrite=False)

    def create(self) -> None:
        if not self.plan.destination.is_dir():
            raise NotADirectoryError(
                f"Output directory does not exist: {self.plan.destination}"
            )

        if not self.directory.resolve().is_relative_to(self.plan.destination.resolve()):
            raise ValueError("Album folder resolves outside the output directory")
        if self.plan.output_mode == OutputMode.RANGE:
            paths = [self.directory / self.plan.manifest_filename]
            if self.plan.write_report:
                paths.append(self.log_path)
            paths.extend(
                self.directory / f.filename
                for f in self.plan.output.files
                if not self.plan.encodings or self.plan.keep_wave
            )
            for path in paths:
                if path.exists():
                    raise FileExistsError(f"Output already exists: {path}")
        else:
            self.directory.parent.mkdir(parents=True, exist_ok=True)
            self.directory.mkdir()
        self.staging.mkdir()
        try:
            self.record(None)
        except BaseException:
            shutil.rmtree(self.staging)
            raise
        self.created = True

    def record(self, result: JobResult | None) -> None:
        plan = asdict(self.plan)
        plan["tags"]["pictures"] = [
            {
                "bytes": len(picture.data),
                "sha256": hashlib.sha256(picture.data).hexdigest(),
                "role": picture.role,
                "description": picture.description,
            }
            for picture in self.plan.tags.pictures
        ]
        manifest = {
            "schema_version": 1,
            "writer": {"name": "OpenAudioCopy", "version": version("openaudiocopy")},
            "plan": plan,
            "effective_audio": (
                "44100 Hz, signed 16-bit little-endian stereo; "
                "processing declared per output file"
            ),
            "checksum": "CRC-32/ISO-HDLC over all PCM bytes; SHA-256",
            "result": asdict(result) if result is not None else None,
        }

        temporary = self.staging / ".job.json.tmp"
        if not self.staging.exists():
            temporary = self.directory / f".{self.plan.job_id}.json.tmp"

        with temporary.open("w", encoding="utf-8") as output:
            paths = ReportPaths(self.directory, self.plan.private_report_paths)
            json.dump(
                paths.document(manifest),
                output,
                indent=2,
                ensure_ascii=False,
                default=str,
            )
            output.write("\n")

        destination = self.directory / self.plan.manifest_filename
        if self._manifest_owned:
            temporary.replace(destination)
        else:
            os.link(temporary, destination)
            self._manifest_owned = True
            temporary.unlink()

    def publish(self, staged: Path, filename: str) -> Path:
        target = self.directory / filename
        # Same-filesystem hard linking publishes the complete file and atomically
        # refuses collisions. Unsupported filesystems fail instead of overwriting.
        os.link(staged, target)
        return target

    def publish_group(
        self, files: tuple[tuple[Path, str], ...], cancel: CancellationToken
    ) -> tuple[Path, ...]:
        """Publish a complete image/CUE pair; roll back only this attempt's links."""
        return publish_files(
            tuple((staged, self.directory / name) for staged, name in files), cancel
        )

    def cleanup(self) -> None:
        if self.created and self.staging.exists():
            shutil.rmtree(self.staging)
