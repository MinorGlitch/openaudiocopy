"""Job-owned staging and publication. Existing user output is never overwritten."""

import shutil
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.planning.output_paths import log_destinations
from openaudiocopy.core.planning.plan import ExtractionPlan

from .manifest import album_rips
from .publication import publish_files


class JobWorkspace:
    def __init__(self, plan: ExtractionPlan) -> None:
        self.plan = plan
        self.directory = plan.output_directory
        # The album folder may hold earlier rips, and another may be running.
        self.staging = self.directory / f".work-{plan.job_id}"
        self.created = False

    @property
    def log_path(self) -> Path:
        """The album log, which reports on the primary output set first."""
        return self.directory / self.plan.log_filename

    @property
    def preset_log_paths(self) -> tuple[tuple[OutputPreset, Path], ...]:
        """Each additional preset's log, in its folder, under the album log's name.

        Presets that share a folder share its log, as EAC appends its secondary
        encoder's report to a log of the same path.
        """
        logs = log_destinations(
            self.plan.output_sets, self.plan.destination, self.plan.log_filename
        )
        return tuple(
            (item.preset, path) for item, path in logs[1:] if item.preset is not None
        )

    def check_available(self) -> None:
        if not self.plan.destination.is_dir():
            raise NotADirectoryError(
                f"Output directory does not exist: {self.plan.destination}"
            )

        for item in self.plan.output_sets:
            directory = item.directory(self.plan.destination)
            if not directory.resolve().is_relative_to(self.plan.destination.resolve()):
                raise ValueError("Output folder resolves outside the output directory")
            if directory.is_symlink() or (
                directory.exists() and not directory.is_dir()
            ):
                raise FileExistsError(f"Output folder is not a folder: {directory}")

        for path in self._planned_files():
            if path.exists() or path.is_symlink():
                raise FileExistsError(f"Output already exists: {path}")

        # The log and the manifest take every rip of the folder. What is
        # already there must be an ordinary file, and the manifest this
        # application's own.
        reports = [self.directory / self.plan.manifest_filename]
        if self.plan.write_report:
            reports.append(self.log_path)
            reports.extend(path for _, path in self.preset_log_paths)
        for path in reports:
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise FileExistsError(f"Output already exists: {path}")
        manifest = reports[0]
        if manifest.exists():
            try:
                album_rips(manifest.read_bytes())
            except ValueError as error:
                raise FileExistsError(
                    f"Output already exists and is not a rip manifest: {manifest}"
                ) from error

    def _planned_files(self) -> list[Path]:
        """List what the job will write into its folders, which may exist."""
        return [self.plan.destination / path for _, path in self.plan.planned_files()]

    def create(self) -> None:
        self.check_available()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.staging.mkdir()
        self.created = True

    def publish_group(
        self, files: tuple[tuple[Path, str], ...], cancel: CancellationToken
    ) -> tuple[Path, ...]:
        """Publish a complete image/CUE pair, or neither file."""
        return publish_files(
            tuple((staged, self.directory / name) for staged, name in files), cancel
        )

    def cleanup(self) -> None:
        if self.created and self.staging.exists():
            shutil.rmtree(self.staging)
