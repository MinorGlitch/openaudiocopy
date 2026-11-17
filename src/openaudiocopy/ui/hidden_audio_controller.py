"""Show first-pregap handling without starting background audio scans."""

from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer

from openaudiocopy.application.gaps import GapAnalysis
from openaudiocopy.core.analysis.gaps import GapResult
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.disc import DiscTrack, TrackKind
from openaudiocopy.core.models.units import SampleRange, sector_position
from openaudiocopy.core.playback.model import Playlist
from openaudiocopy.playback.disc import DiscSource
from openaudiocopy.ui.reading_settings import reading_settings
from openaudiocopy.ui.state import Disc, format_frames
from openaudiocopy.ui.workflows.hidden_audio import show_hidden_audio
from openaudiocopy.ui.workflows.hidden_audio_discovery import HiddenAudioDiscoveryDialog
from openaudiocopy.ui.workflows.range_extraction import save_range

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


class HiddenAudioController(QObject):
    def __init__(self, controller: WindowController) -> None:
        super().__init__(controller)
        self.controller = controller
        self.notice = controller.window.hidden_audio
        self._disc: Disc | None = None
        self._result: GapResult | None = None

        self.notice.analyze_requested.connect(lambda: show_hidden_audio(controller))
        self.notice.listen_requested.connect(lambda: self.open_range())
        self.notice.copy_requested.connect(self.copy)
        controller.engine.progress.connect(self.refresh)
        controller.workspaces.changed.connect(self.refresh)

    def first_track(self) -> DiscTrack | None:
        drive = self.controller.audio_drive
        if drive is None:
            return None
        first = drive.layout.tracks[0]
        if first.number != 1 or first.kind != TrackKind.AUDIO:
            return None
        return first

    def remember(self, disc: Disc, analysis: GapAnalysis) -> None:
        drive = self.controller.audio_drive
        if (
            self.controller.disc is not disc
            or drive is None
            or drive.layout != analysis.layout
        ):
            return
        self._disc = disc
        self._result = next(
            (gap for gap in analysis.gaps if gap.track_number == 1), None
        )
        self.refresh()

    def refresh(self, *_args: object) -> None:
        controller = self.controller
        first = self.first_track()
        if self._disc is not controller.disc:
            self._disc = controller.disc
            self._result = None
        if first is None:
            self.notice.hide()
            return

        if first.pregap_known:
            extent = SampleRange(
                sector_position(first.pregap_start), sector_position(first.start)
            )
            if self._result is not None and self._result.extent != extent:
                self._result = None
            if not extent.frames:
                self.notice.hide()
                return
            length = format_frames(first.start - first.pregap_start)
            status = self._result.status.value if self._result else "Not checked"
            summary = f"Before track 1 · {length} · {status}"
        else:
            self._result = None
            if first.start <= 0:
                self.notice.hide()
                return
            summary = (
                f"Track 1 starts at {format_frames(first.start)} · Gap not checked"
            )

        selected = any(t.number == 1 and t.checked for t in controller.disc.tracks)
        if not selected:
            disposition = "Track copy: omitted, track 1 is unchecked"
        elif controller.gap_handling.policy == GapPolicy.NEXT:
            disposition = "Track copy: included with track 1"
            if not first.pregap_known:
                disposition = "Track copy: included after gap discovery"
        else:
            disposition = "Track copy: omitted by the selected gap policy"

        self.notice.summary.setText(summary)
        self.notice.summary.setToolTip(self._result.reason if self._result else "")
        self.notice.disposition.setText(disposition)
        self.notice.setEnabled(
            not controller.workspaces.busy and not controller.window.closing
        )
        self.notice.show()

    def copy(self, compressed: bool) -> None:
        self.open_range(compressed=compressed)

    def open_range(self, *, compressed: bool | None = None) -> None:
        """Check hidden-audio boundaries, then use ordinary playback or range copy."""
        controller = self.controller
        window = controller.window
        if (
            window.closing
            or controller.workspaces.busy
            or window.active_dialog is not None
        ):
            return
        drive, disc = controller.audio_drive, controller.disc
        first = self.first_track()
        if drive is None or first is None:
            return

        def proceed() -> None:
            if controller.audio_drive is drive and controller.disc is disc:
                self.open_range(compressed=compressed)

        if controller.playback.handoff(proceed):
            return
        dialog = HiddenAudioDiscoveryDialog(
            drive,
            window,
            settings=controller._gap_defaults(),
            store=controller._gap_store(),
        )

        def finished(_result: int) -> None:
            if (
                window.closing
                or controller.workspaces.busy
                or controller.disc is not disc
                or controller.audio_drive is not drive
            ):
                return
            if dialog.error:
                controller._message("Hidden Audio", dialog.error)
                return
            found = dialog.discovery
            if found is None:
                return
            controller.audio_drive = found.drive
            controller._refresh_gaps(found.drive.layout)
            QTimer.singleShot(
                0,
                lambda: self._open_discovered_range(found.drive, disc, compressed),
            )

        # F4 may have found only the nonnegative part. Always use the same
        # bounded discovery as Analyze before choosing an inline action's range.
        window.show_dialog(dialog, media_id=drive.layout.media_id)
        dialog.finished.connect(finished)
        dialog.runner.completed.connect(controller.playback.refresh)
        QTimer.singleShot(0, dialog.start)

    def _open_discovered_range(
        self, drive: AudioDrive, disc: Disc, compressed: bool | None
    ) -> None:
        controller = self.controller
        if (
            controller.window.closing
            or controller.workspaces.busy
            or controller.window.active_dialog is not None
            or controller.audio_drive is not drive
            or controller.disc is not disc
        ):
            return
        first = drive.layout.tracks[0]
        if not first.pregap_known:
            controller._message(
                "Hidden Audio", "The first-track pregap could not be determined."
            )
            return

        selected = SampleRange(
            sector_position(first.pregap_start), sector_position(first.start)
        )
        if not selected.frames:
            return
        if compressed is not None:
            save_range(
                controller,
                selected,
                compressed=compressed,
                drive=drive,
                disc=disc,
                name="Hidden Audio",
            )
            return

        if controller.playback.handoff(
            lambda: self._open_discovered_range(drive, disc, compressed)
        ):
            return
        try:
            reading = reading_settings(
                controller.settings, drive, controller.drive_offsets
            )
        except (ValueError, OSError) as error:
            controller._message("Hidden Audio", str(error))
            return
        controller.playback.service.play(
            DiscSource(drive, correction=reading.correction, overread=reading.overread),
            Playlist((selected,), ("Before track 1",)),
        )
