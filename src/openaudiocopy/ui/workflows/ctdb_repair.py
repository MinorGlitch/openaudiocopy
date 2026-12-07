"""Explicit repair review within the extraction-results worker lifetime."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.application.repair_model import (
    RepairContext,
    RepairOutcome,
    RepairProposal,
)
from openaudiocopy.application.repair_prepare import assess_repair, prepare_repair
from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult


class RepairPanel(QWidget):
    progress = Signal(str)
    completed = Signal(object)
    working = Signal(bool)

    def __init__(
        self,
        dialog: TaskDialog,
        plan: ExtractionPlan,
        result: JobResult,
        provider: CTDBProvider,
        mode: FetchMode,
        queue: EncodingQueue | None = None,
    ) -> None:
        super().__init__(dialog)
        self.dialog, self.plan, self.result = dialog, plan, result
        self.provider, self.mode = provider, mode
        self.queue = queue
        self.context: RepairContext | None = None
        self.proposal: RepairProposal | None = None
        self.outcome: RepairOutcome | None = None

        self.references = QComboBox()
        self.references.setAccessibleName("CTDB recovery reference")
        self.references.setVisible(False)
        self.check = QPushButton("Check CTDB repair…")
        self.apply = QPushButton("Repair and replace")
        self.apply.setEnabled(False)
        self.status = QLabel(
            "CTDB repair can replace this extraction's files after validation. "
            "Temporary audio is removed when this window closes."
        )
        self.status.setWordWrap(True)

        row = QHBoxLayout()
        row.addWidget(self.references, 1)
        row.addWidget(self.check)
        row.addWidget(self.apply)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(row)
        layout.addWidget(self.status)

        self.check.clicked.connect(self.check_repair)
        self.apply.clicked.connect(self.apply_repair)
        self.references.currentIndexChanged.connect(self._selection_changed)
        self.progress.connect(self.status.setText)

    def _selection_changed(self) -> None:
        self.proposal = None
        self.apply.setEnabled(False)
        self.status.setText("Check the selected reference before repairing.")

    def _busy(self, busy: bool) -> None:
        self.check.setEnabled(not busy and self.outcome is None)
        self.references.setEnabled(not busy and self.outcome is None)
        self.apply.setEnabled(
            not busy and self.proposal is not None and self.outcome is None
        )
        self.working.emit(busy)

    def check_repair(self) -> None:
        if self.dialog.busy or self.outcome is not None:
            return
        self.proposal = None
        self.dialog.committing = False
        self._busy(True)
        self.status.setText("Checking available repair data…")
        if self.context is None:
            self.dialog.runner.start(
                lambda cancel: prepare_repair(
                    self.plan, self.result, self.provider, self.mode, cancel
                )
            )
        else:
            context = self.context
            identifier = self.references.currentData()
            self.dialog.runner.start(
                lambda cancel: assess_repair(
                    context, identifier, self.provider, self.mode, cancel
                )
            )

    def apply_repair(self) -> None:
        if self.dialog.busy or self.proposal is None or self.outcome is not None:
            return
        proposal = self.proposal
        self.dialog.committing = True
        self._busy(True)
        self.dialog.runner.start(
            lambda cancel: apply_repair(
                proposal, cancel, self.progress.emit, queue=self.queue
            )
        )

    def task_finished(self, result: TaskResult) -> None:
        self._busy(False)
        if result.error or result.cancelled:
            self.status.setText(
                result.error or "Repair cancelled. Existing files are unchanged."
            )
        elif isinstance(result.value, RepairContext):
            self.context = result.value
            self.references.clear()
            for entry in sorted(
                self.context.database.entries,
                key=lambda item: (-item.confidence, item.identifier),
            ):
                if entry.confidence > 0 and entry.recovery_url:
                    self.references.addItem(
                        f"Reference {entry.identifier} · confidence {entry.confidence}",
                        entry.identifier,
                    )
            self.references.setVisible(True)
            if self.references.count():
                self.check_repair()
            else:
                self.status.setText(
                    "No confirmed reference has recovery data available."
                )
        elif isinstance(result.value, RepairProposal):
            self.proposal = result.value
            count = len({item.word // 2 for item in self.proposal.repair.corrections})
            noun = "stereo sample frame" if count == 1 else "stereo sample frames"
            self.status.setText(
                f"Repair available: {count} {noun}. "
                "Repair and replace keeps the same filenames "
                "and records the changes in the log."
                if count
                else "No changes are needed for this reference."
            )
            self.apply.setEnabled(count > 0)
        elif isinstance(result.value, RepairOutcome):
            self.outcome = result.value
            self._busy(False)
            self.status.setText(
                f"Repaired and verified {self.outcome.corrected_frames} "
                "stereo sample frames."
                + (
                    "\n" + "\n".join(self.outcome.warnings)
                    if self.outcome.warnings
                    else ""
                )
            )
            self.completed.emit(self.outcome)
