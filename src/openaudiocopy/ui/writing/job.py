"""Shared recorder selection and worker lifecycle for copying and calibration."""

from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.writing.service import WriteResult, WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.devices import (
    Recorder,
    RecorderCorrections,
    WritableMedia,
    WriteCompletionAction,
    WriteOptions,
    WriteProgress,
)
from openaudiocopy.devices.writing.disc_types import DiscTypeStore
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

from .dialogs import WriteOptionsDialog, WriteProgressDialog


def notify_written(result: WriteResult, *, enabled: bool, closing: bool) -> None:
    if (
        enabled
        and not closing
        and result.written
        and not result.simulated
        and result.status == "Written"
        and result.verification_status != "Cancelled"
        and result.completion_status != "Cancelled"
    ):
        QApplication.beep()


class RecorderJobWindow(TaskDialog):
    progress_changed = Signal(object)
    message_changed = Signal(str)

    def __init__(self, service: WritingService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Window)
        self.resize(650, 330)
        self.service = service
        self.media: WritableMedia | None = None
        self.last_result: WriteResult | None = None
        self.completion = WriteCompletionAction.LEAVE
        self.beep = False
        # Saved CD-R types, for the overburn questions before writing.
        self.disc_types: DiscTypeStore | None = None
        self.recorder_labels: dict[str, str] = {}
        # The recorder to select first, by its identifier.
        self.preferred_recorder: str | None = None
        self.corrections: Callable[
            [Recorder, CancellationToken], RecorderCorrections
        ] = lambda *_: RecorderCorrections()
        self._pending: Callable[[object], None] = lambda _: None
        self._show_write_result = False
        # Closing was asked for while a disc was recording; it waits for the
        # answer to the stop-writing question.
        self._close_after_cancel = False

        self.content_widget = QWidget()
        self.content = QVBoxLayout(self.content_widget)
        self.content.setContentsMargins(0, 0, 0, 0)
        self.recorder = QComboBox()
        self.refresh = QPushButton("Refresh")
        self.media_label = QLabel("No recorder selected")
        self.media_label.setTextFormat(Qt.TextFormat.PlainText)
        self.write_options = WriteOptionsDialog(self)
        # Test CDs are written for real; a window that offers a test write
        # shows the Write mode row again.
        self.write_options.form.setRowVisible(self.write_options.write_mode, False)
        self.speed = self.write_options.speed
        self.write_offset = self.write_options.write_offset
        self.read_offset = self.write_options.read_offset
        self.verify = self.write_options.verify
        self.overread = self.write_options.overread
        self.cdtext = self.write_options.cdtext
        self.codes = self.write_options.codes
        self.job_progress = WriteProgressDialog(self)
        self.progress = self.job_progress.progress
        self.cancel = self.job_progress.cancel
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.close_button = QPushButton("Close")
        self.virtual_disc_button = QPushButton("Virtual disc…")
        self.virtual_disc_button.hide()
        for button in (self.refresh, self.close_button, self.virtual_disc_button):
            button.setAutoDefault(False)

        layout = QVBoxLayout(self)
        layout.addWidget(self.content_widget, 1)
        self.recorder_widget = QWidget()
        row = QHBoxLayout(self.recorder_widget)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel("Recorder"))
        row.addWidget(self.recorder, 1)
        row.addWidget(self.refresh)
        layout.addWidget(self.recorder_widget)
        layout.addWidget(self.media_label)
        recorder_settings = self.write_options.write_offset.parentWidget()
        assert recorder_settings is not None
        self.recorder_settings = recorder_settings
        self.burn_options = self.write_options
        layout.addWidget(self.status)
        self.action_row = QHBoxLayout()
        layout.addLayout(self.action_row)
        self.action_row.addWidget(self.virtual_disc_button)
        self.action_row.addStretch()
        self.action_row.addWidget(self.close_button)

        self.refresh.clicked.connect(self.discover)
        self.recorder.currentIndexChanged.connect(self.inspect)
        self.job_progress.cancel_requested.connect(self._cancel_job)
        self.job_progress.cancel_declined.connect(self._cancel_declined)
        self.close_button.clicked.connect(self.reject)
        self.progress_changed.connect(self._progress)
        self.message_changed.connect(self._message)

    def run(
        self,
        name: str,
        operation: Callable[[CancellationToken], object],
        accept: Callable[[object], None] = lambda _: None,
        *,
        show_progress: bool = False,
        progress_title: str | None = None,
        show_write_result: bool = False,
        simulated: bool = False,
    ) -> None:
        if self.busy or self._closing:
            return
        self._pending = accept
        self._show_write_result = show_write_result
        if show_progress:
            self.write_options.hide()
            self.job_progress.begin(
                progress_title or name.rstrip("…"), simulated=simulated
            )
        self.status.setText(name)
        self.progress.setRange(0, 0)
        self.runner.start(operation)
        self._controls()

    def reject(self) -> None:
        # Closing this window stops its job. While a disc is recording, that
        # needs the same confirmation as the Cancel button.
        if self.busy and self.job_progress.recording:
            self._close_after_cancel = True
            self.job_progress.request_cancel()
            return
        super().reject()

    def _cancel_job(self) -> None:
        if self._close_after_cancel:
            self._close_after_cancel = False
            super().reject()
        else:
            self.runner.cancel()

    def _cancel_declined(self) -> None:
        if not self._close_after_cancel:
            return
        self._close_after_cancel = False

        # The application may be closing its document windows. Writing goes on,
        # so that close must stop asking this window to end.
        keep_open = getattr(self.parentWidget(), "show_cleanup_problem", None)
        if callable(keep_open):
            keep_open(self)

    def task_finished(self, result: TaskResult) -> None:
        accept, self._pending = self._pending, lambda _: None
        self._close_after_cancel = False
        show_result, self._show_write_result = self._show_write_result, False
        self.progress.setRange(0, 1000)
        success = not result.error and not result.cancelled
        if result.error:
            self.status.setText(result.error)
        elif result.cancelled:
            self.status.setText("Cancelled")
        else:
            try:
                accept(result.value)
            except (ValueError, OSError) as error:
                success = False
                self.status.setText(str(error))
        if self.job_progress.running:
            if isinstance(result.value, WriteResult):
                success = success and (result.value.written or result.value.simulated)
            self.job_progress.finish(
                self.status.text(),
                success=success,
                show_result=show_result,
                write_result=result.value
                if isinstance(result.value, WriteResult)
                else None,
            )
        self._controls()

    def _controls(self) -> None:
        idle = not self.busy and not self._closing
        for widget in (
            self.content_widget,
            self.recorder,
            self.refresh,
            self.speed,
            self.write_options,
            self.virtual_disc_button,
        ):
            widget.setEnabled(idle)
        self.cancel.setEnabled(self.busy)
        self.update_actions(idle)

    def update_actions(self, idle: bool) -> None:
        """Subclasses set eligibility from their own immutable job results."""

    def _message(self, text: str) -> None:
        self.status.setText(text)
        if self.job_progress.running:
            self.job_progress.status.setText(text)

    def _progress(self, value: WriteProgress) -> None:
        if self.job_progress.running:
            self.job_progress.update_progress(value)
        if value.total:
            self.progress.setRange(0, 1000)
            self.progress.setValue(min(1000, value.completed * 1000 // value.total))
        else:
            self.progress.setRange(0, 0)
        self.status.setText(value.stage.value)

    def discover(self) -> None:
        self.run("Finding recorders…", self.service.discover, self._recorders)

    def done(self, result: int) -> None:
        self._closing = True
        self.write_options.hide()
        self.job_progress.hide()
        self.job_progress.result_prompt.reject()
        super().done(result)

    def _recorders(self, value: object) -> None:
        assert isinstance(value, tuple)
        previous = self.recorder.currentData()
        self.recorder.blockSignals(True)
        self.recorder.clear()
        for recorder in value:
            self.recorder.addItem(
                self.recorder_labels.get(recorder.identifier, recorder.name), recorder
            )
        index = self.recorder.findData(previous)
        if index < 0 and self.preferred_recorder is not None:
            index = next(
                (
                    row
                    for row in range(self.recorder.count())
                    if getattr(self.recorder.itemData(row), "identifier", None)
                    == self.preferred_recorder
                ),
                -1,
            )
        if index >= 0:
            self.recorder.setCurrentIndex(index)
        self.recorder.blockSignals(False)
        self.media = None
        QTimer.singleShot(0, self, self.inspect)

    def inspect(self) -> None:
        if self.busy or self._closing:
            return
        recorder = self.recorder.currentData()
        self.media = None
        self.media_label.setText("No writable disc")
        self._controls()
        if not isinstance(recorder, Recorder):
            return

        def inspect(
            token: CancellationToken,
        ) -> tuple[WritableMedia, RecorderCorrections]:
            correction = self.corrections(recorder, token)
            return self.service.inspect(recorder, token), correction

        self.run("Checking disc…", inspect, self._inspection)

    def _inspection(self, value: object) -> None:
        assert isinstance(value, tuple)
        media, corrections = value
        assert isinstance(media, WritableMedia)
        assert isinstance(corrections, RecorderCorrections)
        self.media = media
        self.write_offset.setValue(corrections.write)
        self.read_offset.setValue(corrections.read)
        self.completion = corrections.completion
        self.cdtext.setChecked(corrections.cd_text)
        self.codes.setChecked(corrections.codes)
        self.overread.setChecked(corrections.overread)
        self.speed.clear()
        self.speed.addItem("Recorder default", 0)
        for rate in media.speeds:
            self.speed.addItem(f"{rate / 176.4:.1f}×", rate)
        state = "Blank" if media.blank else "Recorded"
        label = f"{media.kind} · {state}"
        if media.blank:
            label += f" · {media.capacity / 4500:.1f} min"
        self.media_label.setText(label)
        self.status.clear()

    def options(self) -> WriteOptions:
        return WriteOptions(
            speed_kbps=self.speed.currentData(),
            verify=self.verify.isChecked(),
            write_offset=self.write_offset.value(),
            cd_text=self.cdtext.isChecked(),
            codes=self.codes.isChecked(),
            overread=self.overread.isChecked(),
            completion=self.completion,
            leave_open=self.write_options.leave_open(),
            first_track=self.write_options.chosen_first_track(),
            simulate=self.write_options.test_write(),
        )

    def written(self, value: object) -> None:
        assert isinstance(value, WriteResult)
        notify_written(value, enabled=self.beep, closing=self._closing)
        self.last_result = value
        if not value.simulated:
            self.media = None
            self.media_label.setText("Refresh to check the recorded disc")
        lines = [value.status]
        if value.written:
            lines.append(f"Read-back: {value.verification_status}")
            if value.completion_status != "Not requested":
                lines.append(value.completion_status)
        if value.error:
            lines.append(value.error)
        lines.extend(value.warnings)
        lines.extend(value.notes)
        if value.report:
            lines.append(f"Report: {value.report}")
        self.status.setText("\n".join(lines))
