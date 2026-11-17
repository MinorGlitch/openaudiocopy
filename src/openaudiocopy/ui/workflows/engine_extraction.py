"""Progress and completion views for frozen extraction jobs.

Configuration belongs in Options; this window only presents the active job.
"""

import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QTimer, Signal, Slot
from PySide6.QtGui import QCloseEvent, QFontDatabase
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.extraction_records import ExtractionRecords
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.application.recovery.retry import RetryOutcome
from openaudiocopy.application.repair_cleanup import (
    CleanupOutcome,
    discard_repair_source,
)
from openaudiocopy.application.repair_model import RepairOutcome
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.jobs.model import (
    JobPhase,
    JobProgress,
    JobResult,
    PassStatus,
    TrackResult,
)
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode, RecoveryPhase
from openaudiocopy.core.models.units import SampleFrameCount
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.report import result_text, save_report
from openaudiocopy.playback.audition import Audition, saved_auditions
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.ui.engine_bridge import EngineBridge
from openaudiocopy.ui.extraction_context import ExtractionContext
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

from .audition import AuditionDialog
from .ctdb_repair import RepairPanel
from .error_correction import ErrorCorrectionIndicator
from .extraction import ProgressGroup
from .extraction_timing import ProgressClock, audio_position
from .recovery import RecoveryPanel
from .result_actions import ResultActions


class EngineExtractionDialog(QDialog):
    def __init__(
        self,
        plan: ExtractionPlan,
        context: ExtractionContext,
        bridge: EngineBridge,
        parent: QWidget | None = None,
        *,
        available: Callable[[], bool] | None = None,
        resume_id: str | None = None,
    ) -> None:
        super().__init__(parent)

        self.plan, self.context, self.bridge = plan, context, bridge
        self.available = available
        self.resume_id = resume_id
        self.job_result: JobResult | None = None
        self.running = False
        self._dismissed = False
        self._last_status = ""
        self._event: JobProgress | None = None
        self._reported_passes: set[tuple[int, ReadPass]] = set()
        self._reported_comparisons: set[int] = set()
        self.clock = ProgressClock()
        self.setWindowTitle(
            "Testing Audio Data"
            if plan.operation == ExtractionOperation.TEST
            else "Extracting Audio Data"
        )
        self.resize(
            470,
            460 if plan.output_mode in (OutputMode.TRACKS, OutputMode.CATALOG) else 340,
        )

        self.track_label = QLabel("Preparing…")
        self.track_label.setWordWrap(True)
        self.filename = QLabel()
        self.filename.setWordWrap(True)
        self.filename.setVisible(plan.operation != ExtractionOperation.TEST)
        self.track_progress = ProgressGroup(
            "Progress"
            if plan.output_mode in (OutputMode.IMAGE, OutputMode.RANGE)
            else "Track Progress",
            "Range"
            if plan.output_mode in (OutputMode.IMAGE, OutputMode.RANGE)
            else "Track",
            parent=self,
            show_position=True,
        )
        self.total_progress = ProgressGroup("Total Progress", "Total", parent=self)
        self.total_progress.setVisible(
            plan.output_mode
            in (OutputMode.TRACKS, OutputMode.INDICES, OutputMode.CATALOG)
        )
        self.error_correction = ErrorCorrectionIndicator(
            quality=plan.settings.secure.quality,
        )
        self.error_correction.setVisible(plan.settings.read_mode == ReadMode.SECURE)
        correction_label = QLabel("Error correction")
        correction_label.setVisible(plan.settings.read_mode == ReadMode.SECURE)
        # Reserve the styled single-line height even when recovery text is empty.
        self.recovery_label = QLabel("Read attempt")
        self.recovery_label.ensurePolished()
        self.recovery_label.setFixedHeight(self.recovery_label.sizeHint().height())
        self.recovery_label.clear()
        self.recovery_label.setVisible(plan.settings.read_mode == ReadMode.SECURE)
        self.status = QListWidget()
        self.status.setMinimumHeight(90)
        self.status.setAccessibleName("Extraction status")
        self.skip_button = QPushButton("Skip Track")
        self.skip_button.setEnabled(False)
        self.skip_button.setVisible(
            plan.output_mode in (OutputMode.TRACKS, OutputMode.CATALOG)
        )
        self.skip_button.setAutoDefault(False)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setAutoDefault(False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        layout.addWidget(self.track_label)
        layout.addWidget(self.filename)
        layout.addWidget(self.track_progress)
        layout.addWidget(self.total_progress)
        status_row = QHBoxLayout()
        status_row.addWidget(QLabel("Status"))
        status_row.addStretch()
        status_row.addWidget(correction_label)
        status_row.addWidget(self.error_correction)
        layout.addLayout(status_row)
        layout.addWidget(self.recovery_label)
        layout.addWidget(self.status, 1)
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(self.skip_button)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)

        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self._refresh_time)
        self.skip_button.clicked.connect(self.skip_track)
        self.cancel_button.clicked.connect(self.reject)
        bridge.progress.connect(self._progress)
        bridge.prepared.connect(self._prepared)
        bridge.completed.connect(self._completed)

    @Slot(object)
    def _prepared(self, plan: ExtractionPlan) -> None:
        if plan.job_id == self.plan.job_id:
            self.plan = plan

    def start(self) -> None:
        if self.running or self.job_result is not None or self._dismissed:
            return
        if self.bridge.busy or (self.available is not None and not self.available()):
            self.status.addItem("Wait for the current workspace operation to finish.")
            return

        for warning in self.plan.processing_warnings:
            self._status(warning)
        self.clock.start(time.monotonic())
        self.running = True
        self.bridge.start(
            self.plan,
            self.context,
            resume_id=self.resume_id,
        )
        self.timer.start()

    def _status(self, text: str) -> None:
        if text != self._last_status:
            self.status.addItem(text)
            self.status.scrollToBottom()
            self._last_status = text

    @Slot(object)
    def _progress(self, event: JobProgress) -> None:
        if event.job_id != self.plan.job_id or self.job_result is not None:
            return

        self._event = event
        displayed = event
        stage = None
        if event.track_number is not None and self.plan.output_mode in (
            OutputMode.IMAGE,
            OutputMode.RANGE,
        ):
            file = self.plan.output.file_for(event.track_number)
            stage = event.phase, file.filename
            if event.phase in (JobPhase.READING, JobPhase.TESTING):
                tracks = [
                    t
                    for t in self.plan.tracks
                    if any(s.track_number == t.source.number for s in file.spans)
                ]
                prior = sum(
                    self.plan.read_range(t).frames
                    for t in tracks
                    if t.source.number < event.track_number
                )
                displayed = replace(
                    event,
                    track_done=SampleFrameCount(prior + event.track_done),
                    track_total=SampleFrameCount(
                        sum(self.plan.read_range(t).frames for t in tracks)
                    ),
                )
        self.clock.update(displayed, time.monotonic(), stage=stage)
        reading = event.phase in (JobPhase.TESTING, JobPhase.READING)
        self.skip_button.setEnabled(reading and event.track_number is not None)
        if event.track_number is not None:
            track = next(
                t for t in self.plan.tracks if t.source.number == event.track_number
            )
            action = "Test" if event.phase == JobPhase.TESTING else "Copy"
            if self.plan.output_mode in (OutputMode.IMAGE, OutputMode.RANGE):
                heading = f"{action} Range"
            else:
                heading = f"{action} Track {event.track_number:02d}"
            if not reading:
                heading = event.phase.value
            if self.plan.operation == ExtractionOperation.TEST:
                self.track_label.setText(
                    f"{heading}: {track.title}" if track.title else heading
                )
            else:
                self.track_label.setText(heading)
                files = self.plan.output.files_for(event.track_number)
                if event.filename is not None:
                    self.filename.setText(f"Filename: {event.filename}")
                elif len(files) == 1:
                    self.filename.setText(f"Filename: {files[0].filename}")
                else:
                    self.filename.setText(f"{len(files)} index files")
            self._status(heading)
            self.track_progress.position.setText(audio_position(displayed.track_done))
        elif event.phase == JobPhase.PREPARING:
            text = "Preparing…"
            if "AccurateRip" in event.message:
                text = "Checking AccurateRip…"
            elif "CUETools" in event.message:
                text = "Checking CUETools DB…"
            self.track_label.setText(text)
            self._status(text)
        elif event.phase == JobPhase.ENCODING:
            self.track_label.setText("Compressing audio…")
            self._status("Compressing audio…")

        recovery = event.recovery
        if (
            reading
            and recovery is not None
            and recovery.phase == RecoveryPhase.REREADING
        ):
            self.recovery_label.setText(
                f"Read attempt {recovery.attempt} of {recovery.limit}"
            )
        else:
            self.recovery_label.clear()
        self.error_correction.set_recovery(recovery if reading else None)
        self._refresh_time()
        if event.track_result is not None:
            self._report_track(event.track_result)

    def _report_track(self, track: TrackResult, *, final: bool = False) -> None:
        test_copy = self.plan.operation == ExtractionOperation.TEST_COPY
        range_output = self.plan.output_mode == OutputMode.RANGE
        catalog = self.plan.output_mode == OutputMode.CATALOG
        scope = (
            "Source "
            if catalog or self.plan.normalization.enabled or self.plan.effective_trim
            else ""
        )
        for read in track.passes:
            key = track.number, read.kind
            if key in self._reported_passes or read.status in (
                PassStatus.NOT_STARTED,
                PassStatus.READING,
            ):
                continue
            self._reported_passes.add(key)
            if read.status == PassStatus.COMPLETE and read.digest is not None:
                if not range_output:
                    self._status(
                        f"Track {track.number:02d}: {scope}{read.kind.value} CRC "
                        f"{read.digest.crc32}"
                    )
                if self.plan.settings.use_accuraterip:
                    label = (
                        f"{read.kind.value} AccurateRip" if test_copy else "AccurateRip"
                    )
                    self._status(
                        f"Track {track.number:02d}: {scope}{label} "
                        f"{read.accuraterip.display_status.lower()}"
                    )
            else:
                self._status(
                    f"Track {track.number:02d}: {read.kind.value} "
                    f"{read.status.value.lower()}"
                )
        if (
            test_copy
            and not range_output
            and track.number not in self._reported_comparisons
            and (
                final
                or all(
                    (track.number, kind) in self._reported_passes for kind in ReadPass
                )
            )
        ):
            self._reported_comparisons.add(track.number)
            self._status(f"Track {track.number:02d}: {track.comparison.value}")

    def _refresh_time(self) -> None:
        if self._event is None:
            return
        current, total = self.clock.values(time.monotonic())
        for group, values in (
            (self.track_progress, current),
            (self.total_progress, total),
        ):
            group.set_percent(values.percent)
            group.elapsed.setText(values.elapsed)
            group.remaining.setText(values.remaining)
            group.speed.setText(values.speed)

    @Slot(object)
    def _completed(self, result: JobResult) -> None:
        if result.job_id != self.plan.job_id:
            return

        self._refresh_time()
        self.timer.stop()
        self.job_result = result
        self.running = False
        self.skip_button.setEnabled(False)
        self.cancel_button.setText("OK")
        self.cancel_button.setEnabled(True)
        self.cancel_button.setDefault(True)
        self.track_label.setText(result.phase.value)
        self.recovery_label.clear()
        self.error_correction.set_recovery(None)
        if result.failure:
            self._status(result.failure.message)

        for track in result.tracks:
            self._report_track(track, final=True)
        if self.plan.output_mode == OutputMode.RANGE:
            for read in result.file_passes:
                if read.status == PassStatus.COMPLETE and read.digest is not None:
                    digest = read.source_digest or read.digest
                    scope = (
                        "Source "
                        if self.plan.normalization.enabled or self.plan.effective_trim
                        else ""
                    )
                    self._status(f"Range: {scope}{read.kind.value} CRC {digest.crc32}")
        if (
            self.plan.output_mode == OutputMode.CATALOG
            or self.plan.normalization.enabled
            or self.plan.effective_trim
        ):
            for read in result.file_passes:
                if read.status == PassStatus.COMPLETE and read.digest is not None:
                    self._status(
                        f"{read.file.filename}: Output {read.kind.value} CRC "
                        f"{read.digest.crc32}"
                    )
        for verification in result.ctdb:
            if self.plan.settings.use_ctdb:
                scope = (
                    "Source "
                    if self.plan.output_mode == OutputMode.CATALOG
                    or self.plan.normalization.enabled
                    or self.plan.effective_trim
                    else ""
                )
                self._status(f"{scope}CUETools DB: {verification.status.value.lower()}")
        for warning in result.warnings:
            self._status(warning)
        self._status(
            "Audio testing complete"
            if result.phase == JobPhase.COMPLETED
            and result.operation == ExtractionOperation.TEST
            else result.phase.value
        )

    def skip_track(self) -> None:
        event = self._event
        if (
            not self.running
            or not self.skip_button.isEnabled()
            or event is None
            or event.track_number is None
        ):
            return
        kind = ReadPass.TEST if event.phase == JobPhase.TESTING else ReadPass.COPY
        answer = QMessageBox.question(
            self, "Skip Track", "Skip the current reading pass?"
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        # The worker can finish this track while the confirmation is open.
        if self.bridge.skip_track(event.track_number, kind):
            self.skip_button.setEnabled(False)
            self._status("Skipping track…")

    def request_cancel(self) -> None:
        self.bridge.cancel()
        self.skip_button.setEnabled(False)
        self.cancel_button.setText("Cancelling…")
        self.cancel_button.setEnabled(False)

    def reject(self) -> None:
        if self.running:
            self.request_cancel()
        elif self.job_result is not None:
            self.accept()
        else:
            self._dismissed = True
            super().reject()

    def done(self, result: int) -> None:
        if self.running:
            self.request_cancel()
            return
        self._dismissed = True
        self.timer.stop()
        super().done(result)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.running:
            self.request_cancel()
            event.ignore()
        else:
            super().closeEvent(event)


class EngineResultsDialog(TaskDialog):
    result_changed = Signal(object)
    cleanup_failed = Signal(str)

    def __init__(
        self,
        result: JobResult,
        parent: QWidget | None = None,
        *,
        plan: ExtractionPlan | None = None,
        provider: CTDBProvider | None = None,
        mode: FetchMode = FetchMode.OFFLINE,
        playback: PlaybackService | None = None,
        encoders: EncodingQueue | None = None,
        drive: AudioDrive | None = None,
        accuraterip: AccurateRipProvider | None = None,
        records: ExtractionRecords | None = None,
        handoff: Callable[[Callable[[], None]], bool] | None = None,
        tasks: ExtractionTasks | None = None,
    ) -> None:
        super().__init__(parent)

        self.job_result = result
        self.plan, self.playback = plan, playback
        self.provider, self.mode, self.encoders = provider, mode, encoders
        self._discarding = False
        self._keep_working = False
        self._saved_tasks = tasks
        self._done_code: int = QDialog.DialogCode.Rejected
        self.auditions: tuple[Audition, ...] = ()
        self.setWindowTitle("Status and Error Messages")
        self.resize(800, 520)

        layout = QVBoxLayout(self)
        self.status = QLabel("Track status and errors")
        layout.addWidget(self.status)

        self._report_text = result_text(result)
        self.report = QPlainTextEdit(self._report_text)
        self.report.setReadOnly(True)
        self.report.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        )
        self.report.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(self.report, 1)

        self.recovery_options = ResultActions(self)
        layout.addWidget(self.recovery_options)

        self.recovery_panel: RecoveryPanel | None = None
        if result.saved_audio is not None and plan is not None:
            self.recovery_panel = RecoveryPanel(
                self,
                plan,
                result,
                drive,
                accuraterip=accuraterip,
                ctdb=provider,
                mode=mode,
                records=records,
                handoff=handoff,
                tasks=tasks,
            )
            self.recovery_panel.completed.connect(self._recovery_completed)
            self.recovery_panel.working.connect(self._working)
            self.recovery_options.panel_layout.addWidget(self.recovery_panel)

        self.repair_panel: RepairPanel | None = None
        self.repair_layout = QVBoxLayout()
        self.recovery_options.panel_layout.addLayout(self.repair_layout)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        buttons.accepted.connect(self.accept)
        if plan is not None and playback is not None:
            self.auditions = saved_auditions(result, plan)
            self.errors_button = buttons.addButton(
                "Possible Errors", QDialogButtonBox.ButtonRole.ActionRole
            )
            self.errors_button.setEnabled(bool(self.auditions))
            self.errors_button.clicked.connect(self.audition_errors)
        self.save_button = buttons.addButton(
            "Create Log", QDialogButtonBox.ButtonRole.ActionRole
        )
        self.save_button.clicked.connect(self.choose_log_file)
        self.keep_button = buttons.addButton(
            "Keep working files and close", QDialogButtonBox.ButtonRole.ActionRole
        )
        self.keep_button.setVisible(False)
        self.keep_button.clicked.connect(self._keep_and_close)
        layout.addWidget(buttons)
        self._install_repair_panel()

    def _keep_and_close(self) -> None:
        if not self.busy:
            self._keep_working = True
            self.done(self._done_code)

    def _working(self, busy: bool) -> None:
        if not self._discarding:
            self.recovery_options.set_busy(busy)
        self.save_button.setEnabled(not busy)
        if hasattr(self, "errors_button"):
            self.errors_button.setEnabled(bool(self.auditions) and not busy)

    def _install_repair_panel(self) -> None:
        if self.repair_panel is not None:
            self.repair_layout.removeWidget(self.repair_panel)
            self.repair_panel.deleteLater()
            self.repair_panel = None
        if (
            self.job_result.repair_audio is not None
            and self.plan is not None
            and self.provider is not None
        ):
            self.repair_panel = RepairPanel(
                self,
                self.plan,
                self.job_result,
                self.provider,
                self.mode,
                self.encoders,
            )
            self.repair_panel.completed.connect(self._repair_completed)
            self.repair_panel.working.connect(self._working)
            self.repair_layout.addWidget(self.repair_panel)
        self.recovery_options.setVisible(
            self.recovery_panel is not None or self.repair_panel is not None
        )

    def _recovery_completed(self, outcome: object) -> None:
        if not isinstance(outcome, RetryOutcome):
            return
        self.plan, self.job_result = outcome.plan, outcome.result
        self._report_text = result_text(outcome.result)
        self.report.setPlainText(self._report_text)
        self.status.setText(outcome.result.phase.value)
        if outcome.result.database_recovery:
            recovery = outcome.result.database_recovery[-1]
            if recovery.completed:
                self.status.setText(f"Audio recovered with {recovery.method}")
        if self.playback is not None:
            self.auditions = saved_auditions(outcome.result, outcome.plan)
        self._install_repair_panel()
        self.result_changed.emit(self.job_result)

    def audition_errors(self) -> None:
        if self.auditions and self.playback is not None:
            from openaudiocopy.ui.editor.inspection import show_child

            show_child(AuditionDialog(self.auditions, self.playback, self), self)

    def _repair_completed(self, outcome: object) -> None:
        if (
            isinstance(outcome, RepairOutcome)
            and self.plan is not None
            and self.playback is not None
        ):
            # Keep the original read results, but audition the files now on disk. Repair
            # can restore boundary silence and change the rendered file lengths.
            rendered = replace(self.job_result, outputs=outcome.outputs)
            self.auditions = saved_auditions(rendered, self.plan)
            self.errors_button.setEnabled(bool(self.auditions))

        if isinstance(outcome, RepairOutcome):
            self.job_result = replace(
                self.job_result, repair_audio=outcome.retained_audio
            )
            self._report_text = outcome.log_text
            self.report.setPlainText(self._report_text)

    def _task_finished(self, result: TaskResult) -> None:
        # A recovery worker may have appended new reads before cancellation. Always
        # consume its result before deciding which temporary files to discard.
        if self._discarding:
            self._discarding = False
            self.committing = False
            if isinstance(result.value, CleanupOutcome):
                self.job_result = result.value.result
                error = result.value.error
            else:
                error = result.error or "Temporary audio cleanup was cancelled"
            if error:
                self._closing = False
                self.status.setText(f"Could not remove temporary audio: {error}")
                self._working(False)
                self.keep_button.setVisible(True)
                self.cleanup_failed.emit(error)
                return
            super().done(self._done_code)
            return
        self.task_finished(result)

    def task_finished(self, result: TaskResult) -> None:
        handled = self.recovery_panel is not None and self.recovery_panel.task_finished(
            result
        )
        if not handled and self.repair_panel is not None:
            self.repair_panel.task_finished(result)
        if self._closing and not self.busy:
            self.done(QDialog.DialogCode.Rejected)

    def reject(self) -> None:
        if self._discarding:
            return
        if self.busy:
            self._closing = True
            self.runner.cancel()
        else:
            self.done(QDialog.DialogCode.Rejected)

    def done(self, result: int) -> None:
        if self.recovery_panel is not None and self.recovery_panel.waiting:
            self.recovery_panel.cancel_recovery()
        if self.busy:
            self.reject()
            return
        retained_for_restart = self.job_result.saved_audio is not None
        if (
            not self._keep_working
            and not retained_for_restart
            and self.job_result.repair_audio is not None
        ):
            self._discarding = True
            self.committing = True
            self._done_code = result
            self._working(True)
            self.status.setText("Removing temporary working audio…")
            self.runner.start(
                lambda cancel: discard_repair_source(self.job_result, cancel)
            )
            return
        super().done(result)

    def save_log(self, path: Path, *, append: bool = False) -> None:
        save_report(path, self._report_text, overwrite=not append, append=append)

    def choose_log_file(self) -> None:
        name = self.job_result.log_path or Path("OpenAudioCopy.log")
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Save Extraction Log",
            str(name),
            "Log files (*.log)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if filename:
            path = Path(filename)
            append = False
            if path.exists():
                choice = self._existing_log_action(path)
                if choice is None:
                    return
                append = choice
            try:
                self.save_log(path, append=append)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, "Save Extraction Log", str(error))

    def _existing_log_action(self, path: Path) -> bool | None:
        message = QMessageBox(self)
        message.setWindowTitle("Save Extraction Log")
        message.setText(f"{path.name} already exists.")
        message.setInformativeText("Append this report or replace the existing log?")
        append = message.addButton("Append", QMessageBox.ButtonRole.AcceptRole)
        replace = message.addButton("Replace", QMessageBox.ButtonRole.DestructiveRole)
        message.addButton(QMessageBox.StandardButton.Cancel)
        message.setDefaultButton(append)
        message.exec()

        if message.clickedButton() is append:
            return True
        if message.clickedButton() is replace:
            return False
        return None
