"""Job-owned staging and publication. Existing user output is never overwritten."""

import os
import shutil
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.planning.output_paths import output_destinations
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.encoding.planning import extraction_encoding
from openaudiocopy.encoding.playlist import plan_playlist

from .publication import publish_files


class JobWorkspace:
    def __init__(self, plan: ExtractionPlan) -> None:
        self.plan = plan
        self.directory = plan.output_directory
        self.staging = self.directory / (
            f".work-{plan.job_id}" if plan.output_mode == OutputMode.RANGE else ".work"
        )
        self.created = False

    @property
    def log_path(self) -> Path:
        name = (
            f"{self.plan.range_name}.log"
            if self.plan.output_mode == OutputMode.RANGE
            else f"OpenAudioCopy-{self.plan.job_id}.log"
        )
        return self.directory / name

    def check_available(self) -> None:
        if not self.plan.destination.is_dir():
            raise NotADirectoryError(
                f"Output directory does not exist: {self.plan.destination}"
            )

        if not self.directory.resolve().is_relative_to(self.plan.destination.resolve()):
            raise ValueError("Album folder resolves outside the output directory")
        playlists = []
        if self.plan.playlist.enabled and self.plan.operation.writes_audio:
            encoding = extraction_encoding(self.plan)
            if not self.plan.encodings or self.plan.keep_wave:
                playlists.append(plan_playlist(encoding, self.directory))
            playlists.extend(
                plan_playlist(encoding, self.directory, preset)
                for preset in self.plan.encodings
            )
        if self.plan.output_mode == OutputMode.RANGE:
            paths = [self.directory / self.plan.manifest_filename]
            paths.extend(playlist.destination for playlist in playlists)
            if self.plan.write_report:
                paths.append(self.log_path)
            if self.plan.operation.writes_audio:
                paths.extend(
                    path
                    for file in self.plan.output.files
                    for path in output_destinations(
                        self.directory,
                        file.filename,
                        self.plan.output_mode,
                        self.plan.encodings,
                        keep_wave=self.plan.keep_wave,
                    )
                )
            for path in paths:
                if path.exists() or path.is_symlink():
                    raise FileExistsError(f"Output already exists: {path}")
        elif self.directory.exists() or self.directory.is_symlink():
            raise FileExistsError(f"Output folder already exists: {self.directory}")

    def create(self) -> None:
        self.check_available()
        if self.plan.output_mode != OutputMode.RANGE:
            self.directory.parent.mkdir(parents=True, exist_ok=True)
            self.directory.mkdir()
        self.staging.mkdir()
        self.created = True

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
