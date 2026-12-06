"""Disc information, write choices and progress stay separate from the layout."""

from PySide6.QtCore import QElapsedTimer, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QCloseEvent, QFontDatabase, QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.writing.service import WriteResult
from openaudiocopy.core.writing.devices import (
    RecorderCorrections,
    WritableMedia,
    WriteProgress,
    WriteStage,
)
from openaudiocopy.core.writing.model import SESSION_PREGAP, WritePlan
from openaudiocopy.core.writing.progress import SpeedMeter, write_position

from .results import write_message

# From these stages on the recorder owns the disc: stopping leaves it unusable.
RECORDING_STAGES = (WriteStage.CHECKING, WriteStage.WRITING, WriteStage.FINALIZING)


def cd_time(sectors: int) -> str:
    sign = "−" if sectors < 0 else ""
    minutes, remainder = divmod(abs(sectors), 75 * 60)
    seconds, frames = divmod(remainder, 75)
    return f"{sign}{minutes:02d}:{seconds:02d}.{frames:02d}"


# EAC's CD artist for a CD of various artists, and how it recognises one.
VARIOUS_ARTISTS = "Various Artists"
UPC_LENGTH_WRONG = "UPC must contain 13 characters !"


def is_various_artists(artist: str) -> bool:
    return artist.strip().casefold().startswith("various")


class DiscInformationDialog(QDialog):
    """EAC's CD Information, with OAC's composer.

    As in EAC, Various artists is the CD artist "Various Artists": the box is
    ticked for an artist that starts with "various", and ticking it puts that
    artist in place of the typed one, which unticking brings back.
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("CD Information")
        self.resize(480, 230)
        self.title = QLineEdit()
        self.various = QCheckBox("Various artists")
        self.performer = QLineEdit()
        self.composer = QLineEdit()
        self.catalog = QLineEdit()
        # The artist typed before Various artists was ticked.
        self._typed = ""
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.addRow("CD title", self.title)
        form.addRow("", self.various)
        form.addRow("CD artist", self.performer)
        form.addRow("CD composer", self.composer)
        form.addRow("CD UPC", self.catalog)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

        self.various.toggled.connect(self._various_toggled)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

    def showEvent(self, event: QShowEvent) -> None:
        # The box follows the artist each time the dialog opens.
        various = is_various_artists(self.performer.text())
        self._typed = "" if various else self.performer.text()
        with QSignalBlocker(self.various):
            self.various.setChecked(various)
        if various:
            self.performer.setText(VARIOUS_ARTISTS)
        self.performer.setEnabled(not various)
        super().showEvent(event)

    def _various_toggled(self, checked: bool) -> None:
        if checked:
            self._typed = self.performer.text()
            self.performer.setText(VARIOUS_ARTISTS)
        else:
            self.performer.setText(self._typed)
        self.performer.setEnabled(not checked)

    def accept(self) -> None:
        catalog = self.catalog.text().strip()
        # EAC's 13 characters; OAC also takes a 12-digit UPC-A, which it
        # writes with its leading zero.
        if catalog and not (
            len(catalog) == 13 or (len(catalog) == 12 and catalog.isdigit())
        ):
            QMessageBox.warning(self, "Error Message", UPC_LENGTH_WRONG)
            return
        if self.various.isChecked() or is_various_artists(self.performer.text()):
            self.performer.setText(VARIOUS_ARTISTS)
        super().accept()


class WriteOptionsDialog(QDialog):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("CD Write Options")
        self.resize(460, 350)
        self.available = QLabel("—")
        self.required = QLabel("—")
        self.speed = QComboBox()
        self.speed.addItem("Recorder default", 0)
        self.write_mode = QComboBox()
        self.write_mode.addItem("No Test Write", False)
        self.write_mode.addItem("Only Test Write", True)
        self.first_track = QSpinBox()
        self.first_track.setRange(1, 99)
        self.close_mode = QComboBox()
        self.close_mode.addItem("Close CD", False)
        self.close_mode.addItem("Leave CD open", True)
        self.close_mode.setToolTip(
            "Leave CD open lets another session follow. Audio CD players play "
            "the first session only."
        )
        # The number the disc's next track gets, unless another is chosen.
        self._continuing = 1
        self.verify = QCheckBox("Read back and compare audio")
        self.verify.setChecked(True)
        self.cdtext = QCheckBox("Write CD-Text")
        self.cdtext.setChecked(True)
        self.codes = QCheckBox("Write MCN / ISRC")
        self.codes.setChecked(True)
        # The recorder's offsets and overread, from Drive Options as in EAC;
        # set when its disc is checked.
        self.offsets = RecorderCorrections()
        self.error = QLabel()
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setWordWrap(True)
        self.write = QPushButton("Write CD")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton(self.write, QDialogButtonBox.ButtonRole.ActionRole)

        form = QFormLayout()
        # Kept so a window can hide a row it does not use.
        self.form = form
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        # EAC's fields, in its order; OpenAudioCopy's own options follow.
        form.addRow("Free space on CD :", self.available)
        form.addRow("Space needed for current job :", self.required)
        form.addRow("First track number to be written :", self.first_track)
        form.addRow("Write speed :", self.speed)
        form.addRow("Write mode :", self.write_mode)
        form.addRow("Close mode :", self.close_mode)
        layout = QVBoxLayout(self)
        self.layout_ = layout
        layout.addLayout(form)
        for option in (self.verify, self.cdtext, self.codes):
            layout.addWidget(option)
        layout.addWidget(self.error)
        layout.addWidget(buttons)

        buttons.rejected.connect(self.reject)

    def add_options(self, *options: QWidget) -> None:
        """A window's own options, under EAC's fields as in its image dialog."""
        for position, option in enumerate(options, 1):
            self.layout_.insertWidget(position, option)

    def test_write(self) -> bool:
        return bool(self.write_mode.currentData())

    def leave_open(self) -> bool:
        return bool(self.close_mode.currentData())

    def chosen_first_track(self) -> int | None:
        """The first track number, or None to continue the disc's numbering."""
        value = self.first_track.value()
        return None if value == self._continuing else value

    def describe(self, media: WritableMedia | None, plan: WritePlan | None) -> None:
        """The space a session has on the disc, and what this recorder offers.

        Space is counted from the end of the session's first pregap: the whole
        disc for a first session, and what follows the next lead-in on a disc
        left open.
        """
        self.error.clear()
        if media is None or plan is None:
            self.available.setText("No writable disc")
            self.required.setText("—")
            return
        audio_start = plan.session.program + SESSION_PREGAP
        self.available.setText(cd_time(max(0, media.capacity - audio_start)))
        self.required.setText(cd_time(plan.lead_out - audio_start))

        caps = media.capabilities
        self._continuing = media.next_session().first_track
        self.first_track.setValue(self._continuing)
        self.first_track.setEnabled(bool(caps.first_track_number))
        self.first_track.setToolTip(
            ""
            if caps.first_track_number
            else "This recorder cannot start the track numbers elsewhere."
        )
        self.close_mode.setEnabled(bool(caps.leave_open))
        if not caps.leave_open:
            self.close_mode.setCurrentIndex(0)


class WriteProgressDialog(QDialog):
    cancel_requested = Signal()
    cancel_declined = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("CD Write")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumWidth(520)
        self.running = False
        self.compact = False
        self.stopping = False
        self.simulated = False
        self.stage: WriteStage | None = None
        self.clock = QElapsedTimer()
        self.plan: WritePlan | None = None
        self.speed_meter = SpeedMeter()
        self.track = QProgressBar()
        self.track.setRange(0, 1000)
        self.track.setFormat("—")
        self.buffer = QProgressBar()
        self.buffer.setRange(0, 100)
        self.buffer.setFormat("—")
        self.written = QLabel("0.00 MB")
        self.speed = QLabel("—")
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.status.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
        )
        self.elapsed = QLabel("00:00")
        self.remaining = QLabel("—")
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.cancel = QPushButton("Cancel")
        self.result_prompt = QMessageBox(parent)
        self.result_prompt.setWindowModality(Qt.WindowModality.WindowModal)
        self.result_prompt.setTextFormat(Qt.TextFormat.PlainText)
        self.result_prompt.setStandardButtons(QMessageBox.StandardButton.Ok)
        self.cancel_confirmation = QMessageBox(self)
        self.cancel_confirmation.setWindowModality(Qt.WindowModality.WindowModal)
        self.cancel_confirmation.setWindowTitle("Stop Writing")
        self.cancel_confirmation.setIcon(QMessageBox.Icon.Warning)
        self.cancel_confirmation.setTextFormat(Qt.TextFormat.PlainText)
        self.cancel_confirmation.setText("Stop writing this disc?")
        self.cancel_confirmation.setInformativeText(
            "A disc that is only partly written cannot be used. "
            "A CD-RW can be erased and written again."
        )
        self.stop_writing = self.cancel_confirmation.addButton(
            "Stop Writing", QMessageBox.ButtonRole.DestructiveRole
        )
        continue_writing = self.cancel_confirmation.addButton(
            "Continue Writing", QMessageBox.ButtonRole.RejectRole
        )
        self.cancel_confirmation.setDefaultButton(continue_writing)
        self.cancel_confirmation.setEscapeButton(continue_writing)
        buttons = QDialogButtonBox()
        buttons.addButton(self.cancel, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.setCenterButtons(True)
        buttons.setMinimumHeight(self.cancel.sizeHint().height())

        # EAC's layout: Track, CD, Status and Buffer, then Written and Speed
        # beside Time and Est. Remaining.
        form = QGridLayout()
        form.setColumnStretch(1, 1)
        form.setColumnStretch(3, 1)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        self._field_labels: dict[str, QLabel] = {}
        for row, column, span, name, field in (
            (0, 0, 3, "Track", self.track),
            (1, 0, 3, "CD", self.progress),
            (2, 0, 3, "Status", self.status),
            (3, 0, 3, "Buffer", self.buffer),
            (4, 0, 1, "Written", self.written),
            (5, 0, 1, "Speed", self.speed),
            (4, 2, 1, "Time", self.elapsed),
            (5, 2, 1, "Est. Remaining", self.remaining),
        ):
            label = QLabel(name)
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            self._field_labels[name] = label
            form.addWidget(label, row, column)
            form.addWidget(field, row, column + 1, 1, span)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(14)
        layout.addLayout(form)
        layout.addWidget(buttons)

        self.cancel.clicked.connect(self.request_cancel)
        self.cancel_confirmation.finished.connect(self._cancel_answered)
        self.set_compact(False)

    def set_compact(self, compact: bool) -> None:
        """EAC's small template: Done and Est. Remaining, same job lifecycle."""
        self.compact = compact
        self._field_labels["CD"].setText("Done" if compact else "CD")
        for name, field in (
            ("Track", self.track),
            ("Status", self.status),
            ("Buffer", self.buffer),
            ("Written", self.written),
            ("Speed", self.speed),
            ("Time", self.elapsed),
        ):
            self._field_labels[name].setVisible(not compact)
            field.setVisible(not compact)

    def begin(
        self,
        title: str | None = None,
        *,
        simulated: bool = False,
        plan: WritePlan | None = None,
        compact: bool | None = None,
    ) -> None:
        """plan, when known, places the progress on the disc's tracks;
        compact, when given, chooses EAC's small Done / Est. Remaining form."""
        if compact is not None:
            self.compact = compact
        if title is None:
            title = "CD Write Simulation" if simulated else "CD Write"
        self.setWindowTitle(title)
        self.running = True
        self.stopping = False
        self.simulated = simulated
        self.stage = None
        self.plan = plan
        self.speed_meter = SpeedMeter()
        self.set_compact(self.compact)
        self.clock.start()
        self.track.setValue(0)
        self.track.setFormat("—")
        self.buffer.setValue(0)
        self.buffer.setFormat("—")
        self.written.setText("0.00 MB")
        self.speed.setText("—")
        self.remaining.setText("—")
        self.status.setText("Preparing audio…")
        self.progress.setRange(0, 0)
        self.result_prompt.reject()
        self.cancel.setEnabled(True)
        self.cancel.show()
        self.adjustSize()
        self.show()

    def update_progress(self, value: WriteProgress) -> None:
        self.stage = value.stage
        self._show_position(value)
        if value.buffer is not None:
            self.buffer.setValue(value.buffer)
            self.buffer.setFormat("%p%")
        if not self.stopping:
            self.status.setText(value.stage.value)
        if value.total:
            self.progress.setRange(0, 1000)
            self.progress.setValue(min(1000, value.completed * 1000 // value.total))
        else:
            self.progress.setRange(0, 0)
        seconds = self.clock.elapsed() // 1000 if self.clock.isValid() else 0
        self.elapsed.setText(f"{seconds // 60:02d}:{seconds % 60:02d}")
        # As in EAC, the remaining time follows from the time so far.
        if value.total and value.completed and value.stage in RECORDING_STAGES:
            left = seconds * (value.total - value.completed) // value.completed
            self.remaining.setText(f"{left // 60:02d}:{left % 60:02d}")

    def _show_position(self, value: WriteProgress) -> None:
        number = f"{value.track:02d}" if value.track is not None else "—"
        position = None
        if self.plan is not None and value.stage in RECORDING_STAGES:
            position = write_position(self.plan, value)
        if position is None:
            self.track.setFormat(number)
            return
        if position.track is not None:
            number = f"{position.track:02d}"
        self.track.setValue(round((position.track_share or 0) * 1000))
        self.track.setFormat(f"{number} · %p%")
        self.written.setText(f"{position.written_bytes / 1_048_576:.2f} MB")
        seconds = self.clock.elapsed() / 1000 if self.clock.isValid() else 0.0
        if value.stage == WriteStage.WRITING:
            speed = self.speed_meter.add(seconds, position.sector)
            if speed is not None:
                self.speed.setText(f"{speed:.1f} X")

    def finish(
        self,
        message: str,
        *,
        success: bool = False,
        show_result: bool = True,
        write_result: WriteResult | None = None,
    ) -> None:
        self.running = False
        self.cancel_confirmation.hide()
        self.progress.setRange(0, 1000)
        self.progress.setValue(1000 if success else 0)
        lines = message.splitlines()
        summary = [line for line in lines[:2] if not line.startswith("Report:")]
        self.status.setText("\n".join(summary) if summary else "Finished")
        super().accept()

        parent = self.parentWidget()
        if self.compact or not show_result or parent is None or not parent.isVisible():
            return
        self.result_prompt.setWindowTitle(self.windowTitle())
        if write_result is not None:
            presentation = write_message(write_result)
            heading = presentation.heading
            detail = presentation.detail
            warning = presentation.warning
        else:
            heading = summary[0] if summary else "Finished"
            detail = "\n".join(summary[1:])
            warning = not success
        self.result_prompt.setIcon(
            QMessageBox.Icon.Warning if warning else QMessageBox.Icon.Information
        )
        self.result_prompt.setText(heading)
        self.result_prompt.setInformativeText(detail)
        self.result_prompt.setDetailedText(message if len(lines) > len(summary) else "")
        self.result_prompt.open()

    @property
    def recording(self) -> bool:
        """A real disc is with the recorder: cancelling now would ruin it."""
        return (
            self.running
            and not self.stopping
            and not self.simulated
            and self.stage in RECORDING_STAGES
        )

    def request_cancel(self) -> None:
        if not self.running or self.stopping:
            return
        if self.cancel_confirmation.isVisible():
            return

        # Escape and the close button arrive here too. None of them may ruin
        # a disc without the same question EAC asks before stopping a write.
        if self.recording:
            self.cancel_confirmation.open()
            return
        self._stop()

    def _cancel_answered(self) -> None:
        if not self.running or self.stopping:
            return
        if self.cancel_confirmation.clickedButton() is self.stop_writing:
            self._stop()
        else:
            self.cancel_declined.emit()

    def _stop(self) -> None:
        self.stopping = True
        self.cancel.setEnabled(False)
        if self.stage == WriteStage.ERASING:
            self.status.setText(
                "Erasing cannot be interrupted. Waiting for the recorder to finish…"
            )
        else:
            self.status.setText("Stopping…")
        self._field_labels["Status"].show()
        self.status.show()
        self.adjustSize()
        self.cancel_requested.emit()

    def reject(self) -> None:
        if self.running:
            self.request_cancel()
        else:
            self.result_prompt.reject()
            super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.running:
            self.request_cancel()
            event.ignore()
        else:
            super().closeEvent(event)


class CueEditorDialog(QDialog):
    apply_requested = Signal(str)

    def __init__(self, text: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit CUE Sheet")
        self.resize(760, 520)
        self.editor = QPlainTextEdit(text)
        self.editor.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        )
        self.error = QLabel()
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setWordWrap(True)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        layout = QVBoxLayout(self)
        layout.addWidget(self.editor, 1)
        layout.addWidget(self.error)
        layout.addWidget(self.buttons)
        self.buttons.accepted.connect(
            lambda: self.apply_requested.emit(self.editor.toPlainText())
        )
        self.buttons.rejected.connect(self.reject)

    def set_busy(self, busy: bool) -> None:
        self.editor.setEnabled(not busy)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not busy)
