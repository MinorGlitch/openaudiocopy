"""Show first-pregap handling without starting background audio scans."""

from typing import TYPE_CHECKING

from PySide6.QtCore import QObject

from openaudiocopy.application.gaps import GapAnalysis
from openaudiocopy.core.analysis.gaps import GapResult
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.disc import DiscTrack, TrackKind
from openaudiocopy.core.models.units import SampleRange, sector_position
from openaudiocopy.ui.state import Disc, format_frames
from openaudiocopy.ui.workflows.hidden_audio import show_hidden_audio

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
