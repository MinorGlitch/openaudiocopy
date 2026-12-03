"""CUE-first review and progress for file splitting, independent of the loaded CD."""

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.cue_text import CdTextChoices, CdTextSelectionRequired
from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.model import (
    MetadataPreference,
    SplitOptions,
    SplitPlan,
    SplitProgress,
    SplitResult,
)
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.disc_metadata.text_codes import language_name
from openaudiocopy.core.models.processing import PcmProcessing
from openaudiocopy.core.planning.output_paths import primary_set
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.id3 import id3_settings
from openaudiocopy.preferences.naming import naming_settings
from openaudiocopy.preferences.normalization import normalization_settings
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


class SplitAudioDialog(TaskDialog):
    progressed = Signal(object)

    def __init__(
        self,
        cue: Path,
        destination: Path,
        mode: SplitMode,
        settings: Preferences,
        queue: EncodingQueue,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.cue, self.destination, self.mode = cue, destination, mode
        self.settings, self.queue = settings, queue
        self.plan: SplitPlan | None = None
        self.split_result: SplitResult | None = None
        self._started = False
        self._dismissed = False
        self.setWindowTitle("Split Audio by CUE Sheet")
        self.resize(740, 480)
        self.setMinimumWidth(560)

        self.heading = QLabel(f"{cue.name}\n{mode.value}")
        self.heading.setWordWrap(True)
        self.output = QComboBox()
        self.output.addItem("WAV", False)
        self.output.addItem("Enabled output presets", True)
        self.text_encoding = QComboBox()
        self.text_encoding.addItem("Unicode (automatic)", "auto")
        self.text_encoding.addItem("Windows-1252", "cp1252")
        self.cdtext_language = QComboBox()
        self.cdtext_label = QLabel("CD-Text language")
        self.cdtext_language.hide()
        self.cdtext_label.hide()
        self.create_cue = QCheckBox("Create a CUE sheet for the split files")
        self.create_cue.setChecked(True)
        self.cue_metadata = QCheckBox("Use CUE metadata instead")
        self.cue_metadata.setToolTip(
            "By default, keep embedded tags and fill missing fields from the CUE. "
            "Select this to prefer fields supplied by the CUE."
        )
        self.processing = QLabel("None")
        self.processing.setWordWrap(True)
        self.files = QTreeWidget()
        self.files.setHeaderLabels(("Output file", "Source length"))
        self.files.setRootIsDecorated(False)
        self.files.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.files.header().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        self.files.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)
        self.location = QLineEdit(str(destination))
        self.location.setReadOnly(True)
        self.location.setToolTip(str(destination))
        self.browse = QPushButton("Change folder…")
        self.status = QLabel("Reading CUE sheet…")
        self.status.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setVisible(False)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.start_button = buttons.addButton(
            "Split", QDialogButtonBox.ButtonRole.ActionRole
        )
        self.start_button.setEnabled(False)
        self.close_button = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        self.options = QWidget()
        form = QFormLayout(self.options)
        form.setContentsMargins(0, 0, 0, 0)
        form.addRow("Output", self.output)
        form.addRow("CUE text", self.text_encoding)
        form.addRow(self.cdtext_label, self.cdtext_language)
        form.addRow("Processing", self.processing)
        form.addRow("Output folder", self.location)
        form.addRow("", self.browse)
        form.addRow(self.create_cue)
        form.addRow(self.cue_metadata)
        layout = QVBoxLayout(self)
        layout.addWidget(self.heading)
        layout.addWidget(self.options)
        layout.addWidget(self.files, 1)
        layout.addWidget(self.status)
        layout.addWidget(self.progress)
        layout.addWidget(buttons)

        self.start_button.clicked.connect(self.start_split)
        buttons.rejected.connect(self.reject)
        self.output.currentIndexChanged.connect(self.prepare)
        self.text_encoding.currentIndexChanged.connect(self.prepare)
        self.cdtext_language.currentIndexChanged.connect(self.prepare)
        self.create_cue.toggled.connect(self.prepare)
        self.cue_metadata.toggled.connect(self.prepare)
        self.browse.clicked.connect(self.choose_folder)
        self.progressed.connect(self.update_progress)
        QTimer.singleShot(0, self, self.prepare)

    def done(self, result: int) -> None:
        if self.busy:
            self.reject()
            return
        self._dismissed = True
        super().done(result)

    def choose_folder(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self, "Choose output folder", str(self.destination)
        )
        if selected and not self._closing and not self._dismissed:
            self.destination = Path(selected)
            self.prepare()

    def _controls(self, enabled: bool) -> None:
        for control in (
            self.output,
            self.text_encoding,
            self.cdtext_language,
            self.create_cue,
            self.cue_metadata,
            self.browse,
        ):
            control.setEnabled(enabled)
        self.start_button.setEnabled(enabled and self.plan is not None)

    def _display(self, phase: str) -> None:
        working = phase == "working"
        self.options.setVisible(phase == "review")
        self.files.setVisible(not working)
        self.start_button.setVisible(phase == "review")
        self.progress.setVisible(working)
        self.resize(740, 170 if working else 480)

    def prepare(self) -> None:
        if self.busy or self._closing or self._dismissed or self._started:
            return
        self.plan = None
        self.files.clear()
        self._controls(False)
        self._display("working")
        self.status.setText("Reading CUE sheet…")
        try:
            presets = (
                tuple(p for p in self.settings.output_presets if p.enabled)
                if self.output.currentData()
                else ()
            )
            if self.output.currentData() and not presets:
                raise ValueError(
                    "Enable an output preset in Compression Options first."
                )
            options = SplitOptions(
                id3=id3_settings(self.settings.snapshot),
                mode=self.mode,
                naming=naming_settings(self.settings.snapshot),
                processing=PcmProcessing(
                    normalization=normalization_settings(self.settings.snapshot),
                    trim_silence=bool(self.settings.get("extraction/trim_silence")),
                ),
                encodings=presets,
                keep_wave=bool(self.settings.get("encoding/keep_wave")),
                create_cue=self.create_cue.isChecked(),
                private_report_paths=bool(
                    self.settings.get("tools/private_report_paths")
                ),
                metadata_preference=(
                    MetadataPreference.CUE
                    if self.cue_metadata.isChecked()
                    else MetadataPreference.EMBEDDED
                ),
            )
            encoding = str(self.text_encoding.currentData())
            cdtext_block = self.cdtext_language.currentData()
        except ValueError as error:
            self.status.setText(str(error))
            self._controls(True)
            self._display("review")
            return

        def prepare(cancel: CancellationToken) -> SplitPlan | CdTextChoices:
            try:
                return prepare_split(
                    self.cue,
                    self.destination,
                    options,
                    cancel,
                    encoding=encoding,
                    cdtext_block=cdtext_block,
                )
            except CdTextSelectionRequired as error:
                return error.choices

        self.runner.start(prepare)

    def start_split(self) -> None:
        if self.plan is None or self.busy or self._closing or self._started:
            return
        plan = self.plan
        self._started = True
        self._controls(False)
        self._display("working")
        self.runner.start(
            lambda cancel: run_split(
                plan, cancel, self.progressed.emit, queue=self.queue
            )
        )

    def update_progress(self, event: object) -> None:
        if not isinstance(event, SplitProgress):
            return
        self.status.setText(
            event.stage + (f": {event.filename}" if event.filename else "")
        )
        self.progress.setRange(0, 1000 if event.total else 0)
        if event.total:
            self.progress.setValue(min(1000, event.done * 1000 // event.total))

    def task_finished(self, result: TaskResult) -> None:
        if isinstance(result.value, CdTextChoices):
            self.cdtext_language.blockSignals(True)
            self.cdtext_language.clear()
            self.cdtext_language.addItem("Select language…", None)
            for block in result.value.blocks:
                self.cdtext_language.addItem(
                    f"{language_name(block.language)} · {block.number + 1}",
                    block.number,
                )
            self.cdtext_language.blockSignals(False)
            self.cdtext_language.show()
            self.cdtext_label.show()
            self.status.setText("Choose the CD-Text language for these files.")
            self._controls(True)
            self._display("review")
            return
        if isinstance(result.value, SplitPlan):
            self.plan = result.value
            processing = self.plan.layout.output.files[0].processing
            transforms = []
            if processing.normalization.enabled:
                transforms.append(
                    "Peak normalization "
                    f"({processing.normalization.target_percent}% target)"
                )
            if processing.trim_silence:
                transforms.append("Remove silent boundary blocks")
            self.processing.setText("; ".join(transforms) or "None")
            for item in self.plan.layout.files:
                minutes, frames = divmod(item.output.frames, 44_100 * 60)
                duration = f"{minutes:02d}:{frames / 44_100:06.3f}"
                # Files beside the first preset's are listed by name; an
                # additional preset's own folder is shown from the destination.
                album = primary_set(self.plan.encoding.output_sets).folder
                names = []
                for output in self.plan.encoding.output_sets:
                    name = output.filename(item.output.filename)
                    if output.folder != album:
                        name = str(output.relative(name))
                    names.append(name)
                for name in names:
                    QTreeWidgetItem(self.files, (name, duration))
            self.location.setText(str(self.plan.directory))
            self.location.setToolTip(str(self.plan.directory))
            self.status.setText("\n".join(self.plan.warnings) or "Ready to split.")
            self._controls(True)
            self._display("review")
            return
        if isinstance(result.value, SplitResult):
            self.split_result = result.value
            message = (
                f"{self.split_result.status}. "
                f"{len(self.split_result.outputs)} audio files saved."
            )
            if self.split_result.error:
                message += "\n" + self.split_result.error
            self.status.setText(message)
        else:
            self.status.setText(result.error or "Cancelled")
        self.progress.setRange(0, 1000)
        self.progress.setValue(
            1000 if self.split_result and self.split_result.status == "Completed" else 0
        )
        if self._started:
            self._display("results")
            self.close_button.setText("Close")
        else:
            self._controls(True)
            self._display("review")


def show_split(controller: WindowController, mode: SplitMode) -> None:
    window = controller.window
    if window.closing or controller.workspaces.busy or window.active_dialog is not None:
        return
    filename, _ = QFileDialog.getOpenFileName(
        window, "Open CUE Sheet", "", "CUE sheets (*.cue)"
    )
    if not filename or window.closing:
        return
    cue = Path(filename)
    directory = QFileDialog.getExistingDirectory(
        window, "Choose output folder", str(cue.parent)
    )
    if not directory or window.closing:
        return
    window.show_document_window(
        SplitAudioDialog(
            cue,
            Path(directory),
            mode,
            controller.settings,
            controller.workspaces.current.encoders,
            window,
        )
    )
