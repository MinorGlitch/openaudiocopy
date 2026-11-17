"""Load saved CD information once per insertion, without replacing newer edits."""

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QAbstractItemView

from openaudiocopy.application.metadata import MetadataService
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.metadata.models import LookupResult
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.state import Disc
from openaudiocopy.ui.task_runner import TaskResult, TaskRunner

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


@dataclass(frozen=True)
class _Insertion:
    device_id: str
    layout: DiscLayout
    disc: Disc
    current: DiscRecord
    library: Path


class InsertionController(QObject):
    def __init__(self, controller: WindowController) -> None:
        super().__init__(controller)
        self.controller = controller
        self.runner = TaskRunner(self)
        self.runner.completed.connect(self._finished)
        self._pending: _Insertion | None = None
        self._running: _Insertion | None = None
        self._result: TaskResult | None = None

        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._advance)

    def loaded(self, *, known: bool = False) -> None:
        self.dismiss()
        controller = self.controller
        drive = controller.audio_drive
        if drive is None or known or not controller.disc.tracks:
            return

        try:
            current = record_from_disc(
                controller.disc, drive.layout, controller.window.cover.data
            )
            library = controller.persistence.library_location()
        except (OSError, ValueError) as error:
            controller.window.profiles.notice.setText(str(error))
            return

        self._pending = _Insertion(
            device_id=drive.info.identifier,
            layout=drive.layout,
            disc=controller.disc,
            current=current,
            library=library,
        )
        self.timer.start()

    def dismiss(self) -> None:
        self.timer.stop()
        self._pending = None
        self._result = None
        self.runner.cancel()

    def shutdown(self) -> bool:
        self.dismiss()
        return not self.runner.busy

    def _is_current(self, insertion: _Insertion) -> bool:
        controller = self.controller
        drive = controller.audio_drive
        # Layout discovery and drive configuration replace the wrapper, while
        # retaining the device and insertion IDs. Equal TOCs alone are not enough.
        return (
            not controller.window.closing
            and drive is not None
            and drive.info.identifier == insertion.device_id
            and drive.layout.media_id == insertion.layout.media_id
            and controller.disc is insertion.disc
            and controller.persistence.library_location() == insertion.library
        )

    def _unchanged(self, insertion: _Insertion) -> bool:
        controller = self.controller
        try:
            current = record_from_disc(
                controller.disc,
                insertion.layout,
                controller.window.cover.data,
            )
        except ValueError:
            return False
        return current.content_hash == insertion.current.content_hash

    def _advance(self) -> None:
        insertion = self._pending
        if insertion is None or not self._is_current(insertion):
            self.dismiss()
            return
        if self.runner.busy:
            return

        controller = self.controller
        if self._result is None:
            self._running = insertion
            service = MetadataService(insertion.library, None)
            self.runner.start(
                lambda cancel: service.lookup(
                    insertion.layout,
                    insertion.current,
                    cancel,
                    mode=FetchMode.OFFLINE,
                )
            )
            return

        # A tray poll may be inconclusive; wait until the same insertion is
        # confirmed. Never interrupt an extraction or another review dialog.
        if (
            controller.media.check_failed
            or controller.workspaces.busy
            or controller.playback.service.busy
            or controller.window.active_dialog is not None
            or controller.window.table.state() == QAbstractItemView.State.EditingState
            or not controller.window.isVisible()
        ):
            return

        if not self._unchanged(insertion):
            self.dismiss()
            return

        result = self._result
        self.dismiss()
        if result.cancelled:
            return
        if result.error:
            controller.window.profiles.notice.setText(
                f"Could not load saved CD information: {result.error}"
            )
            return

        lookup = result.value
        assert isinstance(lookup, LookupResult)
        if len(lookup.candidates) == 1:
            controller._apply_library_record(lookup.candidates[0].record)
        elif lookup.candidates:
            from openaudiocopy.ui.metadata_controller import show_metadata

            show_metadata(controller.window, provider="local")
        elif controller.settings.get("general/handle_unknown_cd"):
            if controller.settings.get("general/unknown_cd_action") == "edit":
                controller._cd_information()
            else:
                from openaudiocopy.ui.metadata_controller import show_metadata

                show_metadata(controller.window)

    def _finished(self, result: TaskResult) -> None:
        if self._running is self._pending:
            self._result = result
        self._running = None
