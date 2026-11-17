"""Recording controls use the capture service; no PCM or disk work runs here."""

from pathlib import Path
from shutil import disk_usage
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QMicrophonePermission,
    QPermission,
    QSignalBlocker,
    Qt,
    QTimer,
)
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.pcm import CD_PCM, PcmFormat
from openaudiocopy.core.playback.output import PcmOutput
from openaudiocopy.core.recording.model import (
    InputDevice,
    PcmInput,
    RecordingSettings,
    RecordingState,
    RecordingStatus,
)
from openaudiocopy.demo.recording import CONDITIONS, VirtualInput
from openaudiocopy.recording.files import MAX_DATA_BYTES
from openaudiocopy.recording.service import RecordingService
from openaudiocopy.ui.task_runner import TaskResult, TaskRunner
from openaudiocopy.ui.widgets.level_meter import LevelMeter

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


class RecordingWindow(QDialog):
    def __init__(self, controller: WindowController, *, loop: bool = False) -> None:
        super().__init__(controller.window)
        self.setWindowFlags(Qt.WindowType.Window)
        self.controller = controller
        self.loop = loop
        self.virtual = controller.virtual_workspace is not None
        self.service = RecordingService(self)
        self.discovery = TaskRunner(self)
        self.analysis = TaskRunner(self)
        self.storage = TaskRunner(self)
        self._closing = False
        self._closed = False
        self._permission_pending = False
        self._settings: RecordingSettings | None = None
        self._reported_state = RecordingState.READY
        self.setWindowTitle("Loop Record WAV" if loop else "Record WAV")
        self.resize(540, 330)

        self.input = QComboBox()
        self.format = QComboBox()
        self.refresh = QPushButton("Refresh inputs")
        self.condition = QComboBox()
        self.condition.addItems(CONDITIONS)
        self.condition.setVisible(self.virtual)
        self.history = QSpinBox()
        self.history.setRange(1, 600)
        self.history.setValue(30)
        self.history.setSuffix(" s")
        self.history.setVisible(loop)
        self.filename = QLineEdit()
        self.filename.setPlaceholderText("Choose a new WAV filename")
        self.browse = QPushButton("Choose file…")
        self.listen = QCheckBox("Listen through playback output")
        self.arm = QPushButton("Start input")
        self.options_button = QPushButton("Input options…")
        self.peak = QPushButton("Determine recording peak level")
        self.space = QLabel("0.00 MB")
        self.free_space = QLabel("—")
        self.free_time = QLabel("—")
        self.peak_value = QLabel("—")
        self.record = QPushButton("Record")
        self.pause = QPushButton("Pause")
        self.stop = QPushButton("Stop")
        self.discard = QPushButton("Discard…")
        self.editor = QPushButton("Open in editor")
        self.encode = QPushButton("Encode…")
        self.close_button = QPushButton("Close")
        self.time = QLabel("00:00.000")
        font = self.time.font()
        font.setPointSizeF(font.pointSizeF() + 5)
        self.time.setFont(font)
        self.history_time = QLabel("0.0 s")
        self.history_time.setVisible(loop)
        self.meter = LevelMeter()
        self.meter.setAccessibleName("Recording input levels in dBFS")
        self.meter.setToolTip("Input peaks · click to clear peak holds and clipping")
        self.status = QLabel("Ready")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)

        self.options_dialog = QDialog(self)
        self.options_dialog.setWindowTitle(
            "Loop Recording" if loop else "Recording Input"
        )
        self.options_dialog.resize(460, 180)
        form = QFormLayout()
        input_row = QHBoxLayout()
        input_row.addWidget(self.input, 1)
        input_row.addWidget(self.refresh)
        form.addRow("Input", input_row)
        form.addRow("Format", self.format)
        if self.virtual:
            form.addRow("Virtual input", self.condition)
        if loop:
            form.addRow("Time available before Start", self.history)
        settings_buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        options_layout = QVBoxLayout(self.options_dialog)
        options_layout.addLayout(form)
        options_layout.addWidget(settings_buttons)
        settings_buttons.rejected.connect(self.options_dialog.reject)

        information = QGroupBox("Record information")
        details = QFormLayout(information)
        details.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        details.addRow("Recorded time", self.time)
        details.addRow("Recorded space", self.space)
        details.addRow("Free time left on device", self.free_time)
        details.addRow("Free space left on device", self.free_space)
        if loop:
            details.addRow("Preceding audio", self.history_time)
        details.addRow("Filename", self.filename)
        details.addRow("Peak level", self.peak_value)
        middle = QHBoxLayout()
        middle.addWidget(information, 1)
        middle.addWidget(self.meter, 0, Qt.AlignmentFlag.AlignVCenter)
        layout = QVBoxLayout(self)
        layout.addLayout(middle)
        source_actions = QHBoxLayout()
        source_actions.addWidget(self.browse)
        source_actions.addWidget(self.options_button)
        source_actions.addStretch()
        layout.addLayout(source_actions)
        buttons = QHBoxLayout()
        for button in (self.arm, self.record, self.pause, self.stop):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        extras = QHBoxLayout()
        extras.addWidget(self.listen)
        extras.addStretch()
        extras.addWidget(self.discard)
        layout.addLayout(extras)
        layout.addWidget(self.peak)
        layout.addWidget(self.status)
        bottom = QHBoxLayout()
        bottom.addWidget(self.editor)
        bottom.addWidget(self.encode)
        bottom.addStretch()
        bottom.addWidget(self.close_button)
        layout.addLayout(bottom)

        self.refresh.clicked.connect(self._devices)
        self.input.currentIndexChanged.connect(self._formats)
        self.format.currentIndexChanged.connect(self._controls)
        self.browse.clicked.connect(self._choose_file)
        self.options_button.clicked.connect(self.options_dialog.open)
        self.peak.clicked.connect(self._analyze_peak)
        self.analysis.completed.connect(self._peak_finished)
        self.storage.completed.connect(self._space_loaded)
        self.storage_timer = QTimer(self)
        self.storage_timer.setInterval(1500)
        self.storage_timer.timeout.connect(self._refresh_space)
        self.storage_timer.start()
        self.arm.clicked.connect(lambda: self._start(record=False))
        self.record.clicked.connect(self._record)
        self.pause.clicked.connect(self._pause)
        self.stop.clicked.connect(lambda: self.service.command("stop"))
        self.discard.clicked.connect(self._discard)
        self.listen.toggled.connect(self.service.monitor)
        self.editor.clicked.connect(self._edit)
        self.encode.clicked.connect(self._encode)
        self.close_button.clicked.connect(self.reject)
        self.service.changed.connect(self._update)
        self.service.finished.connect(self._finished)
        self.service.warning.connect(self._listening_failed)
        self.discovery.completed.connect(self._devices_loaded)
        controller.playback.service.volume_changed.connect(self.service.set_volume)
        self._devices()

    @property
    def busy(self) -> bool:
        return self._capture_busy or self.storage.busy

    @property
    def _capture_busy(self) -> bool:
        return (
            self.service.busy
            or self.discovery.busy
            or self.analysis.busy
            or self._permission_pending
        )

    def _refresh_space(self) -> None:
        if self.storage.busy or self._closing or not self.filename.text():
            return
        path = Path(self.filename.text()).expanduser().absolute()

        def inspect(token: CancellationToken) -> tuple[Path, int]:
            token.check()
            free = disk_usage(path.parent).free
            token.check()
            return path, free

        self.storage.start(inspect)

    def _space_loaded(self, result: TaskResult) -> None:
        if self._closing:
            self.reject()
            return
        if result.error or result.cancelled:
            self.free_space.setText("Unavailable")
            self.free_time.setText("—")
            return
        assert isinstance(result.value, tuple)
        path, free = result.value
        if path != Path(self.filename.text()).expanduser().absolute():
            return
        self.free_space.setText(f"{free / 1_000_000:.2f} MB")
        format = self.format.currentData()
        if isinstance(format, PcmFormat):
            recorded = self.service.status.frames * format.frame_bytes
            remaining = min(free, max(0, MAX_DATA_BYTES - recorded))
            seconds = remaining // (format.sample_rate * format.frame_bytes)
            hours, rest = divmod(seconds, 3600)
            minutes, seconds = divmod(rest, 60)
            self.free_time.setText(f"{hours}:{minutes:02d}:{seconds:02d}")

    def _devices(self) -> None:
        if self._capture_busy or self._closing:
            return
        if self.virtual:
            self._show_devices(
                (
                    InputDevice(
                        "virtual-input",
                        "Virtual audio input",
                        tuple(
                            PcmFormat(rate, channels, bits)
                            for rate in (44100, 48000, 96000)
                            for channels in (2, 1)
                            for bits in (16, 32)
                        ),
                    ),
                ),
            )
            return

        def discover(cancel: CancellationToken) -> tuple[InputDevice, ...]:
            from openaudiocopy.recording.qt_input import input_devices

            cancel.check()
            return input_devices()

        self.status.setText("Finding audio inputs…")
        self.discovery.start(discover)
        self._controls()

    def _devices_loaded(self, result: TaskResult) -> None:
        if self._closing:
            self.reject()
            return
        if result.error:
            self._show_devices(())
            self.status.setText(result.error)
        elif not result.cancelled:
            assert isinstance(result.value, tuple)
            self._show_devices(result.value)

    def _show_devices(self, devices: tuple[InputDevice, ...]) -> None:
        previous = self.input.currentData()
        self.input.clear()
        for device in devices:
            self.input.addItem(device.name, device)
            if (
                isinstance(previous, InputDevice)
                and previous.identifier == device.identifier
            ):
                self.input.setCurrentIndex(self.input.count() - 1)
        self._formats()
        self.status.setText("Ready" if devices else "No recording input is available.")

    def _formats(self) -> None:
        device = self.input.currentData()
        self.format.clear()
        if isinstance(device, InputDevice):
            for format in device.formats:
                self.format.addItem(format.description, format)
        self._controls()

    def _controls(self) -> None:
        busy = self._capture_busy
        state = self.service.status.state
        idle = not busy and not self._closing
        for widget in (
            self.input,
            self.format,
            self.refresh,
            self.condition,
            self.history,
            self.filename,
            self.browse,
            self.options_button,
        ):
            widget.setEnabled(idle)
        self.arm.setEnabled(idle and self.format.count() > 0)
        self.record.setEnabled(
            not self._closing
            and (
                (idle and not self.loop and self.format.count() > 0)
                or (
                    busy
                    and state == RecordingState.LISTENING
                    and not self._permission_pending
                )
            )
        )
        self.pause.setEnabled(
            busy
            and state in (RecordingState.RECORDING, RecordingState.PAUSED)
            and not self._closing
        )
        self.pause.setText("Resume" if state == RecordingState.PAUSED else "Pause")
        self.stop.setEnabled(
            self.service.busy
            and state != RecordingState.FINISHING
            and not self._closing
        )
        self.discard.setEnabled(self.stop.isEnabled())
        path = self.service.status.path
        self.editor.setEnabled(idle and path is not None)
        self.peak.setEnabled(idle and path is not None)
        self.encode.setEnabled(
            idle
            and path is not None
            and self._settings is not None
            and self._settings.format == CD_PCM
        )
        self.encode.setToolTip(
            ""
            if self._settings is None or self._settings.format == CD_PCM
            else "Convert a working copy to CD quality in the editor before encoding."
        )

    def _choose_file(self) -> None:
        name, _ = QFileDialog.getSaveFileName(
            self, "Record WAV", self.filename.text(), "WAV (*.wav)"
        )
        if name and not self._closing:
            self.filename.setText(name)
            self._refresh_space()

    def _start(self, *, record: bool) -> None:
        if self._capture_busy or self._closing:
            return
        if not self.filename.text():
            self._choose_file()
        if not self.filename.text() or self._closing:
            return
        try:
            settings = RecordingSettings(
                destination=Path(self.filename.text()).expanduser().absolute(),
                format=self.format.currentData(),
                history_seconds=self.history.value() if self.loop else 0,
            )
            if settings.destination.exists() or settings.destination.is_symlink():
                raise ValueError("Choose a new filename; this file already exists")
            if not settings.destination.parent.is_dir():
                raise ValueError("Choose an existing recording folder")
            self._settings = settings
        except (ValueError, OSError) as error:
            self.status.setText(str(error))
            return
        if self.virtual:
            self._begin(record)
            return
        app = QApplication.instance()
        assert app is not None
        permission = QMicrophonePermission()
        status = app.checkPermission(permission)
        if status == Qt.PermissionStatus.Granted:
            self._begin(record)
        elif status == Qt.PermissionStatus.Denied:
            self.status.setText("Allow microphone access in system settings to record.")
        else:
            self._permission_pending = True
            self._controls()

            def granted(permission: QPermission) -> None:
                self._permission_pending = False
                if self._closing or self._closed:
                    self.reject()
                elif permission.status() == Qt.PermissionStatus.Granted:
                    self._begin(record)
                else:
                    self.status.setText("Microphone access was not granted.")
                    self._controls()

            app.requestPermission(permission, self, granted)

    def _begin(self, record: bool) -> None:
        if self._closing or self._closed:
            return

        self.options_dialog.accept()
        assert self._settings is not None
        settings = self._settings
        self.meter.clip_threshold = 1.0 - 1.0 / (
            1 << (settings.format.bits_per_sample - 1)
        )
        device = self.input.currentData()
        assert isinstance(device, InputDevice)
        condition = self.condition.currentText()
        playback = self.controller.playback.service

        def input_factory() -> PcmInput:
            if self.virtual:
                return VirtualInput(condition)
            from openaudiocopy.recording.qt_input import QtPcmInput

            return QtPcmInput()

        def output_factory() -> PcmOutput:
            from openaudiocopy.playback.qt_output import QtPcmOutput

            return QtPcmOutput(settings.format)

        self.peak_value.setText("—")
        self.status.setText("Starting input…")
        self.service.start(
            settings,
            device.identifier,
            input_factory,
            output_factory,
            output_id=playback.device_id,
            volume=playback.volume,
            monitor=self.listen.isChecked(),
            record=record,
        )
        self._controls()

    def _record(self) -> None:
        if self.service.busy:
            self.service.command("record")
        elif not self.loop:
            self._start(record=True)

    def _pause(self) -> None:
        self.service.command(
            "resume" if self.service.status.state == RecordingState.PAUSED else "pause"
        )

    def _listening_failed(self, message: str) -> None:
        with QSignalBlocker(self.listen):
            self.listen.setChecked(False)
        self.status.setText(message)

    def _discard(self) -> None:
        answer = QMessageBox.question(
            self,
            "Discard recording",
            "Discard this recording and stop the input?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.service.command("discard")

    def _update(self) -> None:
        status = self.service.status
        if status.state != self._reported_state:
            self._reported_state = status.state
            self.status.setText(status.state.value)
        if self._settings is not None:
            seconds = status.frames / self._settings.format.sample_rate
            self.time.setText(f"{int(seconds) // 60:02d}:{seconds % 60:06.3f}")
            recorded_bytes = status.frames * self._settings.format.frame_bytes
            self.space.setText(f"{recorded_bytes / 1_000_000:.2f} MB")
            history = status.history_frames / self._settings.format.sample_rate
            self.history_time.setText(f"{history:.1f} s" if self.loop else "")
        self.meter.advance(self.service.levels.take())
        self._controls()

    def _finished(self, status: RecordingStatus) -> None:
        if status.path is not None:
            text = f"Saved: {status.path}"
            if status.error:
                text = (
                    f"Interrupted: {status.error}\n"
                    f"Partial recording saved: {status.path}"
                )
        else:
            text = status.error or "Input stopped. No recording saved."
        self.status.setText(text)
        self._controls()
        if self._closing:
            self.reject()

    def _analyze_peak(self) -> None:
        from openaudiocopy.recording.analysis import recording_peak

        path = self.service.status.path
        if path is None or self._capture_busy or self._closing:
            return
        self.status.setText("Determining peak level…")
        self.analysis.start(lambda token: recording_peak(path, token))
        self._controls()

    def _peak_finished(self, result: TaskResult) -> None:
        if self._closing:
            self.reject()
            return
        if result.error:
            self.status.setText(result.error)
        elif result.cancelled:
            self.status.setText("Cancelled")
        else:
            assert isinstance(result.value, tuple)
            values = tuple(
                "−∞ dBFS" if level is None else f"{level:.2f} dBFS"
                for level in result.value
            )
            self.peak_value.setText(" / ".join(values))
            self.status.setText("Peak level measured")
        self._controls()

    def _edit(self) -> None:
        path = self.service.status.path
        if path is not None and not self._capture_busy and not self._closing:
            from .edit_audio import show_editor

            show_editor(self.controller, path=path)

    def _encode(self) -> None:
        path = self.service.status.path
        if path is not None and not self._capture_busy and not self._closing:
            from .convert_audio import ConvertAudioDialog

            self.controller.window.show_document_window(
                ConvertAudioDialog(
                    (path,),
                    path.parent,
                    self.controller.settings,
                    self.controller.workspaces.current.encoders,
                    self.controller.window,
                )
            )

    def reject(self) -> None:
        self._closing = True
        self._controls()
        self.options_dialog.reject()
        self.discovery.cancel()
        self.analysis.cancel()
        self.storage_timer.stop()
        self.storage.cancel()
        if (
            self.service.shutdown()
            and not self.discovery.busy
            and not self.analysis.busy
            and not self.storage.busy
        ):
            self._closed = True
            super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.busy:
            self.reject()
            event.ignore()
        else:
            self.reject()
            event.accept()


def show_recording(controller: WindowController, *, loop: bool = False) -> None:
    if controller.window.closing:
        return
    for window in controller.window.document_windows:
        if isinstance(window, RecordingWindow):
            if window.loop != loop and not window.busy:
                window.reject()
                break
            window.raise_()
            window.activateWindow()
            if window.loop != loop:
                window.status.setText(
                    "Stop the current input before changing recording mode."
                )
            return
    window = RecordingWindow(controller, loop=loop)
    controller.window.show_document_window(window)
    QTimer.singleShot(0, window, window._controls)
    if loop:
        QTimer.singleShot(0, window.options_dialog, window.options_dialog.open)
