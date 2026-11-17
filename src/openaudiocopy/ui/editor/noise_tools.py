"""Noise-profile files and audition/export of the current reduction preview."""

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QFileDialog

from openaudiocopy.application.editor.files import SavedAudio, save_audio
from openaudiocopy.application.editor.noise_audio import (
    positioned_noise,
    prepare_removed_noise,
)
from openaudiocopy.application.editor.noise_profiles import (
    PROFILE_EXTENSION,
    load_noise_profile,
    save_noise_profile,
)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.audio import AudioSnapshot
from openaudiocopy.core.editor.filters import NoiseProfile, NoiseReduction
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.outputs.replacement import file_sha256

if TYPE_CHECKING:
    from .window import EditorWindow


@dataclass(frozen=True, slots=True)
class ProfileLoaded:
    profile: NoiseProfile


@dataclass(frozen=True, slots=True)
class ProfileSaved:
    path: Path


@dataclass(frozen=True, slots=True)
class RemovedNoise:
    audio: AudioSnapshot
    region: SampleRange
    saved: SavedAudio | None = None


class NoiseTools:
    def __init__(self, window: EditorWindow) -> None:
        self.window = window
        self.removed: RemovedNoise | None = None

    def reset(self) -> None:
        self.removed = None

    @property
    def can_listen(self) -> bool:
        window = self.window
        return bool(
            window.preview
            and not window.working()
            and isinstance(window.preview_effect_settings, NoiseReduction)
        )

    def load_profile(self) -> None:
        window = self.window
        if window.working() or window.preview:
            return
        name, _ = QFileDialog.getOpenFileName(
            window,
            "Load Noise Profile",
            "",
            "Noise profiles (*.oacnoise *.nrp);;"
            "OpenAudioCopy profiles (*.oacnoise);;EAC profiles (*.nrp)",
        )
        if not name:
            return
        window._operation = "load_noise_profile"
        window.start_operation(
            lambda cancel: ProfileLoaded(load_noise_profile(Path(name), cancel))
        )
        window.refresh()

    def save_profile(self) -> None:
        window = self.window
        profile = window.noise_profile
        if window.working() or profile is None:
            return
        name, _ = QFileDialog.getSaveFileName(
            window,
            "Save Noise Profile",
            "noise" + PROFILE_EXTENSION,
            "OpenAudioCopy noise profile (*.oacnoise)",
        )
        if not name:
            return
        destination = Path(name)
        if not destination.suffix:
            destination = destination.with_suffix(PROFILE_EXTENSION)

        def save(cancel: CancellationToken) -> ProfileSaved:
            save_noise_profile(profile, destination, cancel)
            return ProfileSaved(destination)

        window._operation = "save_noise_profile"
        window.start_operation(save)
        window.refresh()

    def removed_noise(self, *, export: bool = False) -> None:
        window = self.window
        if not self.can_listen:
            return
        doc, preview = window.document, window.preview
        region = window._operation_region
        assert doc is not None and preview is not None and region is not None
        channels = window._operation_channels
        destination = None
        stat = None
        if export:
            name, _ = QFileDialog.getSaveFileName(
                window, "Export Removed Noise", "removed noise.wav", "WAV audio (*.wav)"
            )
            if not name:
                return
            destination = Path(name).absolute()
            if not destination.suffix:
                destination = destination.with_suffix(".wav")
            try:
                doc.check_save_path(destination)
                if doc.path and (
                    destination.resolve() == doc.path.resolve()
                    or (destination.exists() and destination.samefile(doc.path))
                ):
                    raise ValueError("Choose a separate file for removed noise")
                if destination.exists() or destination.is_symlink():
                    stat = destination.stat(follow_symlinks=False)
            except (ValueError, OSError) as error:
                window.status.setText(str(error))
                return
        cached = self.removed

        def prepare(cancel: CancellationToken) -> RemovedNoise:
            audio = (
                cached.audio
                if cached
                else prepare_removed_noise(
                    doc.storage,
                    preview,
                    region,
                    cancel,
                    channels=channels,
                    progress=lambda done, total: window.worker_progress.report(
                        "Preparing removed noise", done, total
                    ),
                )
            )
            saved = None
            if destination is not None:
                expected = None
                if stat is not None:
                    if destination.is_symlink() or destination.stat() != stat:
                        raise ValueError("The export destination changed")
                    expected = file_sha256(destination, cancel)
                    if destination.stat() != stat:
                        raise ValueError("The export destination changed")
                saved = save_audio(
                    audio,
                    AudioTags(),
                    destination,
                    expected,
                    cancel,
                    window.worker_progress.report,
                )
            return RemovedNoise(audio, region, saved)

        window._operation = "export_noise" if export else "listen_noise"
        window.start_operation(prepare)
        window.status.setText("Preparing removed noise…")
        window.refresh()

    def finish(self, value: object) -> bool:
        window = self.window
        if isinstance(value, ProfileLoaded):
            window.noise_profile = value.profile
            window._noise_mark = None
            window.update_marks()
            window.status.setText("Noise profile loaded")
        elif isinstance(value, ProfileSaved):
            window.status.setText("Noise profile saved")
        elif isinstance(value, RemovedNoise):
            self.removed = value
            if value.saved:
                window.status.setText(
                    value.saved.cleanup_warning or "Removed noise saved"
                )
            elif not window._closing and window.preview:
                audio = positioned_noise(
                    value.audio, value.region, window.preview.before
                )
                window.play_audio(audio, value.region, AudioTags(), "Removed noise")
                window.status.setText("Removed noise")
        else:
            return False
        return True
