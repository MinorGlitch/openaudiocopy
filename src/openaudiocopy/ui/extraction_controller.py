"""Launch extraction views and present every result through one guarded path."""

from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer

from openaudiocopy.application.extraction_records import ExtractionRecords
from openaudiocopy.application.extraction_tasks.model import ExtractionTask
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.core.models.recovery import RecoveryQuality
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.ui.extraction_context import ExtractionContext
from openaudiocopy.ui.workflows.engine_extraction import (
    EngineExtractionDialog,
    EngineResultsDialog,
)
from openaudiocopy.ui.workflows.extraction_tasks import ExtractionTasksDialog

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


class ExtractionController(QObject):
    def __init__(self, owner: WindowController) -> None:
        super().__init__(owner)
        self.owner = owner

    def _context(
        self,
        plan: ExtractionPlan,
        drive: AudioDrive | None,
        records: ExtractionRecords | None,
    ) -> ExtractionContext:
        owner = self.owner
        workspace = owner.workspaces.current
        return ExtractionContext(
            drive=drive,
            tasks=workspace.extractions,
            encoders=workspace.encoders,
            accuraterip=owner.accuraterip,
            ctdb=owner.ctdb,
            mode=FetchMode.ONLINE
            if not plan.drive.virtual and owner.settings.get("verification/online")
            else FetchMode.OFFLINE,
            records=records,
        )

    def start(
        self,
        plan: ExtractionPlan,
        drive: AudioDrive,
        records: ExtractionRecords,
    ) -> EngineExtractionDialog:
        return self._launch(plan, self._context(plan, drive, records))

    def show_saved(self) -> None:
        owner = self.owner
        if owner.workspaces.busy or owner.window.closing:
            return
        dialog = ExtractionTasksDialog(
            owner.workspaces.current.extractions, owner.window
        )
        dialog.resume_requested.connect(self.resume)
        dialog.results_requested.connect(self.show_result)
        owner.window.show_dialog(dialog)

    def show_result(self, task: ExtractionTask) -> None:
        if task.result is None:
            return
        self._present(
            task.result,
            task.plan,
            self._context(task.plan, self.owner.audio_drive, task.records),
            automatic=False,
        )

    def resume(
        self, task: ExtractionTask, quality: RecoveryQuality | None = None
    ) -> None:
        owner = self.owner
        if owner.workspaces.busy or owner.window.closing:
            return
        drive = owner.audio_drive
        if drive is None and task.needs_drive:
            owner._message(
                "Resume Extraction", "Insert the disc used for this extraction."
            )
            return
        plan = task.plan
        if quality is not None:
            plan = replace(
                plan,
                settings=replace(
                    plan.settings, secure=replace(plan.settings.secure, quality=quality)
                ),
            )
        self._launch(
            plan,
            self._context(plan, drive, task.records),
            resume_id=task.identifier,
            needs_drive=task.needs_drive,
        )

    def _launch(
        self,
        plan: ExtractionPlan,
        context: ExtractionContext,
        *,
        resume_id: str | None = None,
        needs_drive: bool = True,
    ) -> EngineExtractionDialog:
        owner = self.owner
        workspace = owner.workspaces.current
        dialog = EngineExtractionDialog(
            plan,
            context,
            owner.engine,
            owner.window,
            available=lambda: (
                not owner.window.closing
                and not owner.workspaces.busy
                and owner.workspaces.current is workspace
            ),
            resume_id=resume_id,
        )
        show_status = bool(owner.settings.get("general/show_status"))

        def finished() -> None:
            result = dialog.job_result
            if result is not None:
                self._present(
                    result,
                    dialog.plan,
                    dialog.context,
                    automatic=True,
                    show_status=show_status,
                )

        dialog.finished.connect(finished)
        owner.window.show_dialog(dialog)
        if not needs_drive or not owner.playback.handoff(dialog.start):
            QTimer.singleShot(0, dialog, dialog.start)
        return dialog

    def _present(
        self,
        result: JobResult,
        plan: ExtractionPlan,
        context: ExtractionContext,
        *,
        automatic: bool,
        show_status: bool = True,
    ) -> None:
        owner = self.owner
        if owner.window.closing:
            return

        def present() -> None:
            if owner.window.closing or owner.workspaces.closed:
                return
            visible = not automatic or (show_status and owner.window.isVisible())
            dialog = EngineResultsDialog(
                result,
                owner.window,
                plan=plan,
                provider=context.ctdb,
                mode=context.mode,
                playback=owner.playback.service,
                encoders=context.encoders,
                drive=context.drive,
                accuraterip=context.accuraterip,
                records=context.records,
                handoff=owner.playback.handoff,
                tasks=context.tasks,
            )
            dialog.result_changed.connect(owner._extraction_completed)
            dialog.cleanup_failed.connect(
                lambda _error: owner.window.show_cleanup_problem(dialog)
            )
            owner.window.show_dialog(dialog, visible=visible)
            if not visible:
                dialog.reject()

        # The window owns deferred delivery, so destruction cancels it. All service
        # references above belong to the operation that produced this result.
        QTimer.singleShot(0, owner.window, present)
