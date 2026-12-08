"""Launch extraction views and present every result through one guarded path."""

from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer
from shiboken6 import isValid

from openaudiocopy.application.ctdb_submission import (
    CTDBSubmissionService,
    ctdb_drive_name,
    hardware_user_id,
)
from openaudiocopy.application.extraction_records import ExtractionRecords
from openaudiocopy.application.extraction_tasks.model import ExtractionTask
from openaudiocopy.application.power import PowerAction
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.demo.power import VirtualPower
from openaudiocopy.external.ctdb.submission import CTDBSubmitClient
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.ui.extraction_context import ExtractionContext
from openaudiocopy.ui.workflows.engine_extraction import (
    EngineExtractionDialog,
    EngineResultsDialog,
)
from openaudiocopy.ui.workflows.extraction_tasks import ExtractionTasksDialog
from openaudiocopy.ui.workflows.power_warning import PowerWarningDialog

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


def close_progress(dialog: EngineExtractionDialog) -> None:
    """Close a finished run's progress window, unless the user already has."""
    if isValid(dialog) and dialog.isVisible() and not dialog.running:
        dialog.accept()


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
            ctdb_submitter=self._ctdb_submitter(plan, drive),
            mode=FetchMode.ONLINE
            if not plan.drive.virtual and owner.settings.get("verification/online")
            else FetchMode.OFFLINE,
            records=records,
        )

    def _ctdb_submitter(
        self, plan: ExtractionPlan, drive: AudioDrive | None
    ) -> CTDBSubmissionService | None:
        """Who sends the rip to CTDB, or None when the settings say not to.

        A real drive submits only when online lookups are allowed. The virtual
        workspace's transport is closed, so its submissions stay in it.
        """
        owner = self.owner
        settings = owner.settings
        if not (
            settings.get("verification/ctdb")
            and settings.get("verification/ctdb_submit")
        ):
            return None
        if plan.drive.virtual:
            # Synthetic audio may only reach the virtual workspace's closed
            # transport, never a real service.
            if owner.virtual_workspace is None:
                return None
        elif not settings.get("verification/online"):
            return None

        identity = owner.drive_identity
        model = identity.model if identity is not None else plan.drive.name
        drive_name = ctdb_drive_name(model)
        return CTDBSubmissionService(
            CTDBSubmitClient(owner.resources.transport, drive_name),
            user_id=hardware_user_id(),
            drive_name=drive_name,
            review=owner.ctdb_submission_review
            if settings.get("verification/ctdb_submit_review")
            else None,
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
            self._context(task.plan, None, task.records),
            automatic=False,
        )

    def resume(self, task: ExtractionTask) -> None:
        owner = self.owner
        if owner.workspaces.busy or owner.window.closing:
            return

        # Only encoding, publication or cleanup remains, so no disc is needed.
        self._launch(
            task.plan,
            self._context(task.plan, None, task.records),
            resume_id=task.identifier,
        )

    def _launch(
        self,
        plan: ExtractionPlan,
        context: ExtractionContext,
        *,
        resume_id: str | None = None,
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
            power_action=(
                PowerAction(str(owner.settings.get("general/power_action")))
                if owner.settings.get("general/offer_power_action")
                else None
            ),
        )
        show_status = bool(owner.settings.get("general/show_status"))

        def run_finished() -> None:
            result = dialog.job_result
            if result is None:
                return

            # Read the window before it closes.
            plan, context = dialog.plan, dialog.context
            action, box = dialog.power_action, dialog.power_box
            power = (
                action is not None
                and box is not None
                and box.isChecked()
                and result.phase != JobPhase.CANCELLED
            )
            # As in EAC, the progress window closes when the run ends and the
            # status report, when it is shown, follows. Both happen in this one
            # step: work waiting for an idle window, such as the lookup for a
            # just-inserted CD, must not open its window in between.
            close_progress(dialog)
            self._show_results(
                result, plan, context, automatic=True, show_status=show_status
            )
            if power:
                assert action is not None
                self._power_after(action)

        dialog.run_finished.connect(run_finished)
        owner.window.show_dialog(dialog)
        # Playback releases the drive first only when this operation reads a disc.
        if resume_id is not None or not owner.playback.handoff(dialog.start):
            QTimer.singleShot(0, dialog, dialog.start)
        return dialog

    def _power_after(self, action: PowerAction) -> None:
        """EAC's countdown, then shut down, restart or hibernate."""
        owner = self.owner

        def show() -> None:
            if owner.window.closing:
                return
            warning = PowerWarningDialog(action, owner.window)

            def act() -> None:
                try:
                    owner.power.perform(action)
                except OSError as error:
                    owner._message(warning.windowTitle(), str(error))
                    return
                if isinstance(owner.power, VirtualPower):
                    owner.window.profiles.notice.setText(owner.power.describe(action))

            warning.accepted.connect(act)
            owner.window.show_dialog(warning)

        # After the results window, so the countdown is on top of it.
        QTimer.singleShot(0, owner.window, show)

    def _present(
        self,
        result: JobResult,
        plan: ExtractionPlan,
        context: ExtractionContext,
        *,
        automatic: bool,
        show_status: bool = True,
    ) -> None:
        """Show a saved result after the window that asked for it has settled."""
        owner = self.owner
        if owner.window.closing:
            return

        def present() -> None:
            self._show_results(
                result, plan, context, automatic=automatic, show_status=show_status
            )

        # The window owns deferred delivery, so destruction cancels it. All service
        # references above belong to the operation that produced this result.
        QTimer.singleShot(0, owner.window, present)

    def _show_results(
        self,
        result: JobResult,
        plan: ExtractionPlan,
        context: ExtractionContext,
        *,
        automatic: bool,
        show_status: bool = True,
    ) -> None:
        owner = self.owner
        if owner.window.closing or owner.workspaces.closed:
            return

        # An unshown report still takes the window's dialog slot until it has
        # discarded any temporary repair audio.
        visible = not automatic or (show_status and owner.window.isVisible())
        dialog = EngineResultsDialog(
            result,
            owner.window,
            plan=plan,
            provider=context.ctdb,
            mode=context.mode,
            playback=owner.playback.service,
            encoders=context.encoders,
        )
        dialog.cleanup_failed.connect(
            lambda _error: owner.window.show_cleanup_problem(dialog)
        )
        owner.window.show_dialog(dialog, visible=visible)
        if not visible:
            dialog.reject()
