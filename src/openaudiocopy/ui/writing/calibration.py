"""Writer calibration keeps burning, reading and saving as explicit worker jobs."""

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.writing.calibration import (
    BurnedCalibrationDisc,
    CalibrationMeasurement,
    calibrated_offset,
    create_test_disc,
    load_test_disc,
    measure_test_disc,
    write_test_disc,
)
from openaudiocopy.application.writing.progress import ProgressThrottle
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.writing.devices import (
    Recorder,
    WriteOptions,
)
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.writing.offsets import WriterOffset, WriterOffsetStore
from openaudiocopy.ui.task_runner import TaskResult

from .job import RecorderJobWindow
from .measurement import OffsetMeasurementDialog


class CalibrationWindow(RecorderJobWindow):
    measurement_progressed = Signal(int, int)
    # A writer offset was saved: the writer's identity and the offset.
    offset_saved = Signal(object, int)

    def __init__(
        self,
        service: WritingService,
        identity: Callable[[str, CancellationToken], HardwareIdentity],
        offsets: WriterOffsetStore,
        readers: Callable[[CancellationToken], tuple[Recorder, ...]],
        load_reader: Callable[[str, CancellationToken], AudioDrive],
        read_correction: Callable[[HardwareIdentity], int | None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(service, parent)
        self.setWindowTitle("Calibrate Writer Offset")
        self.resize(580, 390)
        self.identity = identity
        self.offsets = offsets
        self.readers = readers
        self.load_reader = load_reader
        self.read_correction = read_correction
        self.burned: BurnedCalibrationDisc | None = None
        self.measurement: CalibrationMeasurement | None = None
        self.job_progress.set_compact(True)
        self.measurement_progress = OffsetMeasurementDialog(self)

        self.test_label = QLabel("No test disc")
        self.test_label.setTextFormat(Qt.TextFormat.PlainText)
        self.test_label.setWordWrap(True)
        self.open_test = QPushButton("Open saved test…")
        self.reader = QComboBox()
        self.reader.setAccessibleName("Read test disc with")
        self.refresh_readers = QPushButton("Refresh")
        self.reader_correction = QLabel("—")
        self.combined = QLabel("—")
        self.writer_correction = QLabel("—")
        self.write_test = QPushButton("Write test disc…")
        self.measure = QPushButton("Measure offset")
        self.save_offset = QPushButton("Save correction")

        write_group = QGroupBox("1. Write test disc")
        write_layout = QVBoxLayout(write_group)
        write_layout.addWidget(self.recorder_widget)
        write_layout.addWidget(self.media_label)
        speed_row = QHBoxLayout()
        speed_row.addWidget(QLabel("Write speed"))
        speed_row.addWidget(self.speed, 1)
        speed_row.addWidget(self.write_test)
        write_layout.addLayout(speed_row)
        self.content.addWidget(write_group)

        measure_group = QGroupBox("2. Measure test disc")
        measure_layout = QVBoxLayout(measure_group)
        test_row = QHBoxLayout()
        test_row.addWidget(self.test_label, 1)
        test_row.addWidget(self.open_test)
        measure_layout.addLayout(test_row)
        reader_row = QHBoxLayout()
        reader_row.addWidget(QLabel("Reader"))
        reader_row.addWidget(self.reader, 1)
        reader_row.addWidget(self.refresh_readers)
        measure_layout.addLayout(reader_row)
        form = QFormLayout()
        form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form.addRow("Reader correction", self.reader_correction)
        form.addRow("Combined offset", self.combined)
        form.addRow("Writer correction", self.writer_correction)
        measure_layout.addLayout(form)
        measure_row = QHBoxLayout()
        measure_row.addStretch()
        measure_row.addWidget(self.measure)
        measure_layout.addLayout(measure_row)
        self.content.addWidget(measure_group)
        self.action_row.insertWidget(0, self.save_offset)
        self.burn_options.hide()

        self.burn_confirmation = QMessageBox(self)
        self.burn_confirmation.setWindowTitle("Write Test Disc")
        self.burn_confirmation.setTextFormat(Qt.TextFormat.PlainText)
        self.burn_confirmation.setStandardButtons(QMessageBox.StandardButton.Cancel)
        self.confirm_write = self.burn_confirmation.addButton(
            "Write test disc", QMessageBox.ButtonRole.AcceptRole
        )
        self.burn_confirmation.setDefaultButton(QMessageBox.StandardButton.Cancel)
        for button in (
            self.refresh,
            self.refresh_readers,
            self.open_test,
            self.close_button,
            self.virtual_disc_button,
            self.write_test,
            self.measure,
            self.save_offset,
        ):
            button.setAutoDefault(False)

        self.open_test.clicked.connect(self.choose_test)
        self.write_test.clicked.connect(self.review_burn)
        self.burn_confirmation.finished.connect(self._confirmed_burn)
        self.measure.clicked.connect(self.measure_disc)
        self.save_offset.clicked.connect(self.save)
        self.refresh_readers.clicked.connect(self.discover_readers)
        self.reader.currentIndexChanged.connect(self.clear_measurement)
        self.recorder.currentIndexChanged.connect(self.clear_measurement)
        self.measurement_progressed.connect(self.measurement_progress.update_progress)
        self.measurement_progress.cancel_requested.connect(self.runner.cancel)
        self._controls()

    def discover(self) -> None:
        def discover(token: CancellationToken) -> object:
            return self.service.discover(token), self.readers(token)

        def accept(value: object) -> None:
            assert isinstance(value, tuple)
            recorders, readers = value
            self._readers(readers)
            self._recorders(recorders)

        self.run("Finding drives…", discover, accept)

    def discover_readers(self) -> None:
        self.clear_measurement()
        self.run("Finding readers…", self.readers, self._readers)

    def _readers(self, value: object) -> None:
        assert isinstance(value, tuple)
        previous = self.reader.currentData()
        self.reader.blockSignals(True)
        self.reader.clear()
        for recorder in value:
            assert isinstance(recorder, Recorder)
            self.reader.addItem(
                self.recorder_labels.get(recorder.identifier, recorder.name), recorder
            )
        index = self.reader.findData(previous)
        if index >= 0:
            self.reader.setCurrentIndex(index)
        self.reader.blockSignals(False)
        self.clear_measurement()

    def clear_measurement(self) -> None:
        self.measurement = None
        self.reader_correction.setText("—")
        self.combined.setText("—")
        self.writer_correction.setText("—")
        self._controls()

    def update_actions(self, idle: bool) -> None:
        self.write_test.setEnabled(idle and self.media is not None and self.media.blank)
        self.measure.setEnabled(
            idle
            and self.burned is not None
            and isinstance(self.reader.currentData(), Recorder)
        )
        self.save_offset.setEnabled(
            idle
            and self.burned is not None
            and self.measurement is not None
            and self.measurement.writer_frames is not None
        )
        self.save_offset.setDefault(self.save_offset.isEnabled())
        self.measure.setDefault(
            self.measure.isEnabled() and not self.save_offset.isEnabled()
        )
        self.write_test.setDefault(
            self.write_test.isEnabled() and not self.measure.isEnabled()
        )

    def review_burn(self) -> None:
        if self.busy or self._closing or self.media is None or not self.media.blank:
            return
        self.burn_confirmation.setText(
            "Write EAC's offset test CD, about 29 minutes of noise, to "
            f"{self.recorder.currentText()}?"
        )
        self.burn_confirmation.open()

    def _confirmed_burn(self, _: int) -> None:
        if self.burn_confirmation.clickedButton() is self.confirm_write:
            self.burn()

    def done(self, result: int) -> None:
        self.burn_confirmation.hide()
        self.measurement_progress.hide()
        super().done(result)

    def task_finished(self, result: TaskResult) -> None:
        super().task_finished(result)
        if self.measurement_progress.running:
            measurement = self.measurement
            self.measurement_progress.finish(
                self.status.text(),
                offset=measurement.combined_frames if measurement is not None else None,
            )

    def choose_test(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Open Writer Offset Test",
            str(self.service.root / "calibration"),
            "Offset test (calibration.json)",
        )
        if filename:
            self.load_test(Path(filename))

    def load_test(self, path: Path) -> None:
        if self.busy or self._closing:
            return
        self.burned = None
        self.test_label.setText("No test disc")
        self.clear_measurement()
        self.run(
            "Opening offset test…",
            lambda token: load_test_disc(path, token),
            self._loaded,
        )

    def _loaded(self, value: object) -> None:
        assert isinstance(value, BurnedCalibrationDisc)
        self.burned = value
        writer = value.test.writer_identity
        self.test_label.setText(f"Test disc written by {writer.model}")
        self.test_label.setToolTip(str(value.test.receipt))
        self.status.setText(
            "\n".join(
                ("Insert the test disc in the selected reader.", *value.result.warnings)
            )
        )

    def burn(self) -> None:
        media = self.media
        if self.busy or self._closing or media is None or not media.blank:
            return
        options = WriteOptions(
            speed_kbps=self.speed.currentData(),
            verify=False,
            write_offset=0,
            cd_text=False,
            codes=False,
            completion=self.completion,
        )
        self.burned = None
        self.test_label.setText("No test disc")
        self.clear_measurement()
        # Even an interrupted write can consume blank media. Only a fresh
        # inspection may make it eligible for another test burn.
        self.media = None
        self.media_label.setText("Refresh to check the disc after writing")
        progress = ProgressThrottle(self.progress_changed.emit)

        def write(token: CancellationToken) -> BurnedCalibrationDisc:
            writer = self.identity(media.recorder.identifier, token)
            test = create_test_disc(self.service.root / "calibration", writer, token)
            return write_test_disc(
                self.service,
                test,
                media,
                options,
                token,
                progress,
            )

        def accept(value: object) -> None:
            assert isinstance(value, BurnedCalibrationDisc)
            self.written(value.result)
            self._loaded(value)

        self.run(
            "Preparing offset test…",
            write,
            accept,
            show_progress=True,
            progress_title="CD Write",
        )

    def measure_disc(self) -> None:
        burned = self.burned
        reader = self.reader.currentData()
        if (
            self.busy
            or self._closing
            or burned is None
            or not isinstance(reader, Recorder)
        ):
            return
        self.clear_measurement()

        def measure(token: CancellationToken) -> CalibrationMeasurement:
            drive = self.load_reader(reader.identifier, token)
            reader_identity = self.identity(reader.identifier, token)
            correction = self.read_correction(reader_identity)
            return measure_test_disc(
                burned,
                drive,
                reader_identity,
                correction,
                token,
                self.measurement_progressed.emit,
            )

        self.job_progress.hide()
        self.measurement_progress.begin(1)
        self.run("Reading offset test…", measure, self._measured)

    def _measured(self, value: object) -> None:
        assert isinstance(value, CalibrationMeasurement)
        self.measurement = value
        correction = value.read_correction
        self.reader_correction.setText(
            "Unknown" if correction is None else f"{correction:+d} samples"
        )
        combined = value.combined_frames
        writer = value.writer_frames
        self.combined.setText(
            "Inconclusive" if combined is None else f"{combined:+d} samples"
        )
        self.writer_correction.setText(
            "—" if writer is None else f"{writer:+d} samples"
        )
        if value.search.offset is None:
            self.status.setText("Passage Not Found")
        elif combined is None:
            self.status.setText(
                "The marker was found, but the read does not match the test disc."
            )
        elif writer is None:
            self.status.setText("Set the reader correction before saving.")
        else:
            self.status.clear()

    def save(self) -> None:
        burned, measurement = self.burned, self.measurement
        if self.busy or self._closing or burned is None or measurement is None:
            return

        def save(token: CancellationToken) -> WriterOffset:
            token.check()
            record = calibrated_offset(burned, measurement)
            self.offsets.save(record)
            return record

        def accept(value: object) -> None:
            assert isinstance(value, WriterOffset)
            model = value.identity.model
            self.status.setText(f"Saved {value.frames:+d} samples for {model}.")
            self.offset_saved.emit(value.identity, value.frames)

        self.run("Saving writer correction…", save, accept)
