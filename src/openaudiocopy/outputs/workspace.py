"""Job-owned staging and publication. Existing user output is never overwritten."""

import shutil
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.planning.output_paths import (
    output_destinations,
    preset_log_destination,
    preset_log_presets,
)
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.encoding.planning import extraction_encoding
from openaudiocopy.encoding.playlist import plan_playlist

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
        return self.directory / self.plan.log_filename

    @property
    def preset_log_paths(self) -> tuple[tuple[OutputPreset, Path], ...]:
        return tuple(
            (
                preset,
                preset_log_destination(
                    self.directory,
                    self.plan.log_filename,
                    self.plan.output_mode,
                    preset,
                ),
            )
            for preset in preset_log_presets(
                self.plan.encodings, keep_wave=self.plan.keep_wave
            )
        )

    def check_available(self) -> None:
        if not self.plan.destination.is_dir():
            raise NotADirectoryError(
                f"Output directory does not exist: {self.plan.destination}"
            )

        if not self.directory.resolve().is_relative_to(self.plan.destination.resolve()):
            raise ValueError("Album folder resolves outside the output directory")
        if self.directory.is_symlink() or (
            self.directory.exists() and not self.directory.is_dir()
        ):
            raise FileExistsError(f"Album folder is not a folder: {self.directory}")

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
        """List what the job will write into its folder, which may already exist."""
        playlists = []
        if self.plan.playlist.enabled and self.plan.operation.writes_audio:
            encoding = extraction_encoding(self.plan)
            if not self.plan.encodings or self.plan.keep_wave:
                playlists.append(plan_playlist(encoding, self.directory))
            playlists.extend(
                plan_playlist(encoding, self.directory, preset)
                for preset in self.plan.encodings
            )

        paths = [playlist.destination for playlist in playlists]
        if not self.plan.operation.writes_audio:
            return paths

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
        if not self.plan.encodings or self.plan.keep_wave:
            paths.extend(
                self.directory / cue.filename for cue in self.plan.output.cue_sheets
            )
        return paths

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
