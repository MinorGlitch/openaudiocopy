"""Read once, keep the checked image, and write it to one or more blank discs."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from time import monotonic

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.writing.copy_storage import (
    CopyImage,
    discard_copy,
    load_copy,
)
from openaudiocopy.application.writing.copying import DiscCopyService
from openaudiocopy.application.writing.progress import ProgressThrottle
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.jobs.model import JobProgress
from openaudiocopy.core.planning.plan import ExtractionSettings
from openaudiocopy.core.writing.devices import WriteProgress, WriteStage
from openaudiocopy.core.writing.model import plan_disc
from openaudiocopy.external.resources import FetchMode

from .job import RecorderJobWindow
from .limits import ask_write_limits, saved_disc_type

# EAC's question when Ask before actually writing is ticked.
ACTUALLY_WRITE = (
    "This function will actually write data to your empty CD-R/CD-RW !\n\n"
    "A CD-R can't be written again afterwards. A CD-RW can be erased and "
    "rewritten though.\n\nDo you really want to continue ?"
)


class CopyDiscWindow(RecorderJobWindow):
    read_progress = Signal(object)

    def __init__(
        self,
        service: DiscCopyService,
        source: Callable[[], tuple[AudioDrive, ExtractionSettings]],
        handoff: Callable[[Callable[[], None]], None],
        parent: QWidget | None = None,
        *,
        mode: FetchMode = FetchMode.OFFLINE,
    ) -> None:
        super().__init__(service.writer, parent)
        self.setWindowTitle("Copy Audio CD")
        self.resize(580, 300)
        self.copy_service = service
        self.source = source
        self.handoff = handoff
        self.mode = mode
        self.image: CopyImage | None = None
        self._accepted_problems: set[Path] = set()
        self._handoff_pending = False

        self.read = QPushButton("Read source CD")
        self.open_image = QPushButton("Open saved copy…")
        self.discard = QPushButton("Discard saved audio…")
        self.copy_label = QLabel("Select the source drive in the main window.")
        self.copy_label.setTextFormat(Qt.TextFormat.PlainText)
        self.copy_label.setWordWrap(True)
        self.metadata_label = QLabel()
        self.metadata_label.setTextFormat(Qt.TextFormat.PlainText)
        self.metadata_label.setWordWrap(True)
        self.metadata_label.hide()
        self.write = QPushButton("Write copy…")
        # EAC's image Write Options: test write, and its two copy options.
        self.write_options.form.setRowVisible(self.write_options.write_mode, True)
        self.delete_image = QCheckBox("Delete image file after write")
        self.delete_image.setToolTip(
            "Deletes the image once the disc is written and read-back, when "
            "requested, matches it. Extraction and writing reports are kept."
        )
        self.ask_before_writing = QCheckBox("Ask before actually writing")
        self.write_options.add_options(self.delete_image, self.ask_before_writing)
        read_group = QGroupBox("1. Read source CD")
        read_layout = QVBoxLayout(read_group)
        read_layout.addWidget(self.copy_label)
        read_layout.addWidget(self.metadata_label)
        sources = QHBoxLayout()
        sources.addWidget(self.read)
        sources.addWidget(self.open_image)
        sources.addWidget(self.discard)
        read_layout.addLayout(sources)
        self.content.addWidget(read_group)
        write_group = QGroupBox("2. Write copy")
        write_layout = QVBoxLayout(write_group)
        write_layout.addWidget(self.recorder_widget)
        write_layout.addWidget(self.media_label)
        write_actions = QHBoxLayout()
        write_actions.addStretch()
        write_actions.addWidget(self.write)
        write_layout.addLayout(write_actions)
        self.content.addWidget(write_group)
        self.content.setAlignment(Qt.AlignmentFlag.AlignTop)
        for button in (self.read, self.open_image, self.discard, self.write):
            button.setAutoDefault(False)

        self.read.clicked.connect(self.read_source)
        self.open_image.clicked.connect(self.open_saved)
        self.discard.clicked.connect(self.discard_saved)
        self.write.clicked.connect(self.review_write_options)
        self.write_options.write.clicked.connect(self.start_write)
        self.read_progress.connect(self._reading_progress)
        self._controls()

    def update_actions(self, idle: bool) -> None:
        self.read.setEnabled(idle and not self._handoff_pending)
        self.discard.setEnabled(idle and self.image is not None)
        self.write.setEnabled(
            idle
            and self.image is not None
            and self.media is not None
            and (self.media.blank or self.media.appendable)
        )
        self.read.setDefault(self.read.isEnabled() and self.image is None)
        self.write.setDefault(self.write.isEnabled())

    def read_source(self) -> None:
        if self.busy or self._closing or self._handoff_pending:
            return
        self._handoff_pending = True
        self._controls()
        self.handoff(self._start_read)

    def _start_read(self) -> None:
        self._handoff_pending = False
        # A playback handoff can finish after this document window was deleted.
        # Its Python continuation must return before calling any Qt method.
        if self._closing:
            return
        if self.busy or not self.isVisible():
            self._controls()
            return
        try:
            drive, settings = self.source()
        except (ValueError, RuntimeError, OSError) as error:
            self.status.setText(str(error))
            self._controls()
            return
        self.image = None
        self.last_result = None
        self.copy_label.setText(f"Reading {drive.info.name}")
        self._show_metadata_summary(())
        mode = self.mode
        last_progress = 0.0

        def progress(value: JobProgress) -> None:
            nonlocal last_progress
            now = monotonic()
            if now - last_progress < 0.1:
                return
            last_progress = now
            self.read_progress.emit(value)

        self.run(
            "Reading source CD…",
            lambda token: self.copy_service.prepare(
                drive,
                settings,
                token,
                progress,
                self.message_changed.emit,
                mode=mode,
            ),
            self.set_image,
            show_progress=True,
        )

    def _reading_progress(self, value: JobProgress) -> None:
        self._message(value.message)
        if self.job_progress.running:
            track = value.track_number
            self.job_progress.track.setFormat(
                f"{track:02d}" if track is not None else "—"
            )
            seconds = self.job_progress.clock.elapsed() // 1000
            self.job_progress.elapsed.setText(f"{seconds // 60:02d}:{seconds % 60:02d}")
        if value.work_total > 0:
            self.progress.setRange(0, 1000)
            self.progress.setValue(
                min(1000, value.work_done * 1000 // value.work_total)
            )

    def set_image(self, value: object) -> None:
        assert isinstance(value, CopyImage)
        self.image = value
        self.last_result = None
        tracks = len(value.opened.project.tracks)
        lines = [
            f"{tracks} tracks ready to copy",
            "Insert a blank disc in the recorder, then refresh it.",
            *value.warnings,
        ]
        if value.read_problems:
            # A copy burns what was read, and read-back only compares the
            # burn with that image, so the read's faults are shown here.
            lines = [
                f"{tracks} tracks read, with problems:",
                *value.read_problems,
                "Read the disc again, or write the copy as it is.",
                *value.warnings,
            ]
        self.copy_label.setText("\n".join(lines))
        self.copy_label.setToolTip(str(value.receipt))
        self._show_metadata_summary(value.metadata_summary)
        self.status.setText("Source read complete")
        self.progress.setValue(1000)
        self._controls()

    def _show_metadata_summary(self, summary: tuple[str, ...]) -> None:
        """Show what was read of CD-Text and disc codes apart from the notices."""
        self.metadata_label.setText("Disc information: " + " ".join(summary))
        self.metadata_label.setVisible(bool(summary))

    def open_saved(self) -> None:
        if self.busy:
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open saved CD copy",
            str(self.copy_service.root),
            "CD copy (copy.json)",
        )
        if path:
            self.run(
                "Checking saved audio…",
                lambda token: load_copy(Path(path), token),
                self.set_image,
            )

    def discard_saved(self) -> None:
        image = self.image
        if self.busy or image is None:
            return
        answer = QMessageBox.question(
            self,
            "Discard saved audio",
            "Delete this working image? Extraction and writing reports are kept.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        def discarded(_: object) -> None:
            self.image = None
            self.copy_label.setText("Saved audio discarded")
            self._show_metadata_summary(())
            self.status.clear()

        self.run(
            "Discarding saved audio…",
            lambda token: discard_copy(image, token),
            discarded,
        )

    def _accepts_read_problems(self, image: CopyImage) -> bool:
        """Ask once per image before writing audio the read could not confirm."""
        if not image.read_problems or image.receipt in self._accepted_problems:
            return True

        question = QMessageBox(self)
        question.setIcon(QMessageBox.Icon.Warning)
        question.setWindowTitle("Copy Audio CD")
        question.setText("The source disc was not read cleanly.")
        question.setInformativeText(
            "\n".join(image.read_problems)
            + "\n\nThe copy will contain this audio as it was read. "
            "Details are in the extraction log beside the saved image."
        )
        write_anyway = question.addButton(
            "Write anyway", QMessageBox.ButtonRole.AcceptRole
        )
        cancel = question.addButton(QMessageBox.StandardButton.Cancel)
        question.setDefaultButton(cancel)
        question.exec()
        if question.clickedButton() is not write_anyway:
            return False

        self._accepted_problems.add(image.receipt)
        return True

    def review_write_options(self) -> None:
        image = self.image
        if self.busy or self._closing or image is None or self.media is None:
            return
        if not self._accepts_read_problems(image):
            return
        try:
            plan = plan_disc(image.opened.project, self.media.next_session())
        except ValueError as error:
            self.status.setText(str(error))
            return
        self.write_options.describe(self.media, plan)
        self.write_options.open()

    def start_write(self) -> None:
        image, media = self.image, self.media
        if self.busy or image is None or media is None:
            return
        options = self.options()
        try:
            session = media.next_session(options.first_track)
            plan = plan_disc(image.opened.project, session)
        except ValueError as error:
            self.write_options.error.setText(str(error))
            return
        disc_type, problem = saved_disc_type(self.disc_types, media)
        if problem:
            self.status.setText(problem)
        answers = ask_write_limits(self.write_options, plan, media, disc_type)
        if answers is None:
            return
        options = replace(
            options,
            short_tracks=answers.short_tracks,
            overburn=answers.overburn,
        )
        if not options.simulate and not self._actually_write():
            return

        correction = self.write_options.offsets.read
        accepted = image.receipt in self._accepted_problems
        delete_image = self.delete_image.isChecked()
        progress = ProgressThrottle(self.progress_changed.emit)
        self.progress_changed.emit(WriteProgress(WriteStage.PREPARING))
        self.run(
            "Preparing copy…",
            lambda token: self.copy_service.write(
                image,
                media,
                options,
                token,
                progress,
                read_correction=correction,
                accept_read_problems=accepted,
                delete_image=delete_image,
            ),
            self.written,
            show_progress=True,
            progress_title="CD Write Simulation" if options.simulate else "CD Write",
            show_write_result=True,
            simulated=options.simulate,
        )

    def _actually_write(self) -> bool:
        if not self.ask_before_writing.isChecked():
            return True
        answer = QMessageBox.question(
            self.write_options,
            "Copy Audio CD",
            ACTUALLY_WRITE,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def written(self, value: object) -> None:
        super().written(value)
        image = self.image
        # Delete image file after write removed it: nothing is left to write.
        if image is not None and not image.receipt.exists():
            self.image = None
            self.copy_label.setText("Image file deleted after writing")
            self._show_metadata_summary(())
            self._controls()

    def done(self, result: int) -> None:
        self._handoff_pending = False
        super().done(result)
