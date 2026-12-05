"""Print Disc Label: choose an image, lay it out on the disc and print it on a
disc in a printer's tray or on a sheet of round labels."""

import hashlib
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QIcon, QImage, QPixmap
from PySide6.QtPrintSupport import QPrintDialog, QPrinter, QPrinterInfo
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFontComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSlider,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.disc_labels import (
    TEMPLATE_FOLDER,
    LabelImage,
    SheetTemplates,
    album_images,
    online_disc_images,
    sheet_templates,
)
from openaudiocopy.core.labels.design import LabelDesign
from openaudiocopy.core.labels.geometry import SheetLayout, media
from openaudiocopy.core.labels.imaging import find_disc
from openaudiocopy.core.labels.saved import (
    Alignment,
    alignment,
    used_labels,
    with_alignment,
    with_used_labels,
)
from openaudiocopy.external.cover_art import CoverArtProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.model import DiscIdentifier
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

from .preview import LabelPreview
from .render import adjusted, export_label, greyscale, print_label

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController

TITLE = "Print Disc Label"
DISC_TARGET = "disc"
THUMBNAIL = 96


class DiscLabelWindow(TaskDialog):
    def __init__(
        self,
        settings: Preferences,
        covers: CoverArtProvider,
        album: tuple[str, str],
        images: tuple[LabelImage, ...],
        identifiers: tuple[DiscIdentifier, ...],
        templates: SheetTemplates,
        template_folder: Path | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.covers = covers
        self.identifiers = identifiers
        self.sheets = {layout.key: layout for layout in templates.layouts}
        self.template_folder = template_folder
        self.design = LabelDesign()
        self.original: QImage | None = None
        self.image: QImage | None = None
        self.slot = 0
        # The images offered, by content, so a search adds each only once.
        self._offered: set[bytes] = set()
        title, artist = album
        self.setWindowTitle(f"{TITLE} — {artist} – {title}" if title else TITLE)

        self.images = QListWidget()
        self.images.setViewMode(QListWidget.ViewMode.IconMode)
        self.images.setIconSize(QSize(THUMBNAIL, THUMBNAIL))
        self.images.setGridSize(QSize(THUMBNAIL + 22, THUMBNAIL + 36))
        self.images.setMovement(QListWidget.Movement.Static)
        self.images.setWrapping(True)
        self.images.setFixedWidth(260)
        self.images.setAccessibleName("Images")
        self.from_file = QPushButton("Image File...")
        self.search = QPushButton("Search Again")
        self.preview = LabelPreview()

        self.zoom = QSlider(Qt.Orientation.Horizontal)
        self.zoom.setRange(20, 800)
        self.rotation = QSpinBox()
        self.rotation.setRange(-180, 180)
        self.rotation.setSuffix("°")
        self.find_disc = QPushButton("Find Disc in Photo")
        self.reset = QPushButton("Reset")
        self.media = QComboBox()
        self.background = _colour_button(self.design.background)
        self.brightness = _adjustment()
        self.contrast = _adjustment()
        self.saturation = _adjustment()
        self.show_text = QCheckBox("Text round the edge")
        self.text = QLineEdit(f"{title}  ·  {artist}" if title else "")
        self.font_family = QFontComboBox()
        self.font_size = QDoubleSpinBox()
        self.font_size.setRange(1.0, 12.0)
        self.font_size.setSingleStep(0.5)
        self.font_size.setSuffix(" mm")
        self.font_size.setValue(self.design.font_size)
        self.font_family.setCurrentFont(QFont(self.design.font_family))
        self.text_colour = _colour_button(self.design.text_colour)

        self.target = QComboBox()
        self.target.addItem("Disc tray printer", DISC_TARGET)
        for layout in templates.layouts:
            self.target.addItem(layout.name, layout.key)
            index = self.target.count() - 1
            self.target.setItemData(
                index, _template_note(layout), Qt.ItemDataRole.ToolTipRole
            )
        self.printer = QComboBox()
        self.printer.addItems(QPrinterInfo.availablePrinterNames())
        self.align = QPushButton("Alignment...")
        self.new_sheet = QPushButton("New Sheet")
        self.open_templates = QPushButton("Templates...")
        self.open_templates.setToolTip(
            "Open the folder for your own label sheet templates"
        )
        self.open_templates.setEnabled(template_folder is not None)
        self.status = QLabel()
        self.status.setWordWrap(True)
        # Templates of the user's that could not be read, and why.
        self.template_problems = QLabel(
            "Label sheet templates not read: " + "; ".join(templates.problems)
        )
        self.template_problems.setWordWrap(True)
        self.template_problems.setVisible(bool(templates.problems))
        self.buttons = QDialogButtonBox()
        self.export = self.buttons.addButton(
            "Export...", QDialogButtonBox.ButtonRole.ActionRole
        )
        self.print = self.buttons.addButton(
            "Print...", QDialogButtonBox.ButtonRole.AcceptRole
        )
        self.buttons.addButton(QDialogButtonBox.StandardButton.Close)

        self._lay_out()
        self._connect()
        self._restore()
        for image in images:
            self._add_image(image)
        if self.images.count():
            self.images.setCurrentRow(0)
        self._search(FetchMode.OFFLINE if self._offline() else FetchMode.ONLINE)

    def _lay_out(self) -> None:
        sources = QVBoxLayout()
        sources.addWidget(_heading("Image"))
        sources.addWidget(self.images, 1)
        row = QHBoxLayout()
        row.addWidget(self.from_file)
        row.addWidget(self.search)
        sources.addLayout(row)

        position = QGroupBox("Position")
        form = QFormLayout(position)
        form.addRow("Zoom:", self.zoom)
        form.addRow("Rotation:", self.rotation)
        row = QHBoxLayout()
        row.addWidget(self.find_disc)
        row.addWidget(self.reset)
        form.addRow(row)

        printing = QGroupBox("Printable area")
        form = QFormLayout(printing)
        form.addRow("Media:", self.media)
        form.addRow("Background:", self.background)

        colour = QGroupBox("Colour")
        form = QFormLayout(colour)
        form.addRow("Brightness:", self.brightness)
        form.addRow("Contrast:", self.contrast)
        form.addRow("Saturation:", self.saturation)

        text = QGroupBox("Text")
        form = QFormLayout(text)
        form.addRow(self.show_text)
        form.addRow(self.text)
        form.addRow("Font:", self.font_family)
        form.addRow("Size:", self.font_size)
        form.addRow("Colour:", self.text_colour)

        side = QVBoxLayout()
        for box in (position, printing, colour, text):
            side.addWidget(box)
        side.addStretch()
        panel = QWidget()
        panel.setLayout(side)
        panel.setFixedWidth(320)

        body = QHBoxLayout()
        body.addLayout(sources)
        body.addWidget(self.preview, 1)
        body.addWidget(panel)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("Print on:"))
        bar.addWidget(self.target)
        bar.addWidget(self.new_sheet)
        bar.addWidget(self.open_templates)
        bar.addSpacing(12)
        bar.addWidget(QLabel("Printer:"))
        bar.addWidget(self.printer, 1)
        bar.addWidget(self.align)
        bar.addSpacing(12)
        bar.addWidget(self.buttons)

        layout = QVBoxLayout(self)
        layout.addLayout(body, 1)
        layout.addWidget(self.template_problems)
        layout.addWidget(self.status)
        layout.addLayout(bar)
        self.resize(1180, 680)

    def _connect(self) -> None:
        self.images.currentItemChanged.connect(self._choose_image)
        self.from_file.clicked.connect(self._open_file)
        self.search.clicked.connect(lambda: self._search(FetchMode.REFRESH))
        self.preview.design_changed.connect(self._set_design)
        self.preview.slot_chosen.connect(self._choose_slot)
        self.zoom.valueChanged.connect(lambda value: self._update(zoom=value / 100))
        self.rotation.valueChanged.connect(lambda value: self._update(rotation=value))
        self.find_disc.clicked.connect(self._find_disc)
        self.reset.clicked.connect(self._reset)
        self.media.currentIndexChanged.connect(self._choose_media)
        self.background.clicked.connect(
            lambda: self._pick_colour(self.background, "background")
        )
        for control in (self.brightness, self.contrast, self.saturation):
            control.valueChanged.connect(self._colours_changed)
        self.show_text.toggled.connect(self._text_changed)
        self.text.textChanged.connect(self._text_changed)
        self.font_family.currentFontChanged.connect(self._text_changed)
        self.font_size.valueChanged.connect(self._text_changed)
        self.text_colour.clicked.connect(
            lambda: self._pick_colour(self.text_colour, "text_colour")
        )
        self.target.currentIndexChanged.connect(self._choose_target)
        self.printer.currentIndexChanged.connect(self._remember_printer)
        self.align.clicked.connect(self._align)
        self.new_sheet.clicked.connect(self._new_sheet)
        self.open_templates.clicked.connect(self._open_templates)
        self.export.clicked.connect(self._export)
        self.print.clicked.connect(self._print)
        self.buttons.rejected.connect(self.reject)

    def _restore(self) -> None:
        """Start from where printing was left: target, media and printer."""
        target = str(self.settings.get("labels/target"))
        index = self.target.findData(target)
        self.target.setCurrentIndex(max(0, index))
        printer = str(self.settings.get("labels/printer")) or (
            QPrinterInfo.defaultPrinterName()
        )
        index = self.printer.findText(printer)
        if index >= 0:
            self.printer.setCurrentIndex(index)
        self.show_text.setChecked(bool(self.text.text()))
        self._choose_target()

    # Images.

    def _add_image(self, image: LabelImage) -> bool:
        digest = hashlib.sha256(image.data).digest()
        picture = QImage.fromData(image.data)
        if digest in self._offered or picture.isNull():
            return False
        self._offered.add(digest)
        icon = QPixmap.fromImage(
            picture.scaled(
                THUMBNAIL,
                THUMBNAIL,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        item = QListWidgetItem(QIcon(icon), image.caption)
        item.setData(Qt.ItemDataRole.UserRole, (picture, image.disc))
        self.images.addItem(item)
        return True

    def _choose_image(self, item: QListWidgetItem | None) -> None:
        if item is None:
            return
        picture, disc = item.data(Qt.ItemDataRole.UserRole)
        self.original = picture
        self.status.clear()
        self.design = replace(self.design, source=None, zoom=1.0, pan=(0.0, 0.0))
        self._recolour()
        if disc:
            # A photo of the disc lays out best around the disc itself.
            self._find_disc()
        self._show()

    def _open_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Image for the Label", "", "Images (*.png *.jpg *.jpeg *.bmp)"
        )
        if not path:
            return
        try:
            data = Path(path).read_bytes()
        except OSError as error:
            QMessageBox.warning(self, TITLE, str(error))
            return
        if not self._add_image(LabelImage(Path(path).name, data)):
            self.status.setText("That image is already offered, or cannot be read.")
            return
        self.images.setCurrentRow(self.images.count() - 1)

    def _search(self, mode: FetchMode) -> None:
        if self.busy:
            return
        if not any(item.scheme == "musicbrainz-release" for item in self.identifiers):
            self.status.setText(
                "Pictures of the disc are looked for on MusicBrainz's Cover Art "
                "Archive; this album has no MusicBrainz release."
            )
            return
        self.status.setText("Looking for pictures of the disc...")
        self.search.setEnabled(False)
        covers, identifiers = self.covers, tuple(self.identifiers)
        self.runner.start(
            lambda cancel: online_disc_images(identifiers, covers, cancel, mode)
        )

    def task_finished(self, result: TaskResult) -> None:
        self.search.setEnabled(True)
        if result.cancelled:
            self.status.clear()
            return
        if result.error:
            self.status.setText(f"No pictures of the disc: {result.error}")
            return
        assert isinstance(result.value, tuple)
        found = [image for image in result.value if isinstance(image, LabelImage)]
        for image in found:
            self._add_image(image)
        self.status.setText(
            f"Found {len(found)} picture(s) of the disc."
            if found
            else "The Cover Art Archive has no picture of this disc."
        )
        if found and self.images.currentRow() < 0:
            self.images.setCurrentRow(0)

    # The design.

    def _update(self, **changes: object) -> None:
        self.design = replace(self.design, **changes)  # type: ignore[arg-type]
        self._show()

    def _set_design(self, design: LabelDesign) -> None:
        self.design = design
        self._show()

    def _recolour(self) -> None:
        if self.original is None:
            self.image = None
            return
        self.image = adjusted(self.original, self.design)

    def _colours_changed(self) -> None:
        self.design = replace(
            self.design,
            brightness=self.brightness.value(),
            contrast=self.contrast.value(),
            saturation=self.saturation.value(),
        )
        self._recolour()
        self._show()

    def _text_changed(self) -> None:
        self._update(
            text=self.text.text() if self.show_text.isChecked() else "",
            font_family=self.font_family.currentFont().family(),
            font_size=self.font_size.value(),
        )

    def _pick_colour(self, button: QToolButton, field: str) -> None:
        current = QColor(getattr(self.design, field))
        chosen = QColorDialog.getColor(current, self, "Colour")
        if not chosen.isValid():
            return
        _paint_button(button, chosen.name())
        self._update(**{field: chosen.name()})

    def _find_disc(self) -> None:
        if self.original is None:
            return
        found = find_disc(greyscale(self.original))
        if found is None:
            self.status.setText("No disc was found in this picture.")
            return
        self.status.setText("The disc was found; drag or zoom to correct it.")
        self._update(source=found, zoom=1.0, pan=(0.0, 0.0), rotation=0.0)

    def _reset(self) -> None:
        self._update(source=None, zoom=1.0, pan=(0.0, 0.0), rotation=0.0)

    def _choose_media(self) -> None:
        layout = self._sheet()
        if layout is not None:
            self._update(media=layout.media)
            return
        key = self.media.currentData()
        if isinstance(key, str):
            self._update(media=media(key))
            self.settings.update({"labels/media": key})

    def _show(self) -> None:
        for control, value in (
            (self.zoom, round(self.design.zoom * 100)),
            (self.rotation, round(self.design.rotation)),
        ):
            control.blockSignals(True)
            control.setValue(value)
            control.blockSignals(False)
        layout = self._sheet()
        used = (
            used_labels(str(self.settings.get("labels/used")), layout.key)
            if layout
            else frozenset()
        )
        self.preview.show_label(
            self.design, self.image, sheet=layout, slot=self.slot, used=used
        )
        has_image = self.image is not None
        self.print.setEnabled(has_image and bool(self.printer.count()))
        self.export.setEnabled(has_image)
        self.find_disc.setEnabled(has_image)

    # Where it prints.

    def _sheet(self) -> SheetLayout | None:
        return self.sheets.get(str(self.target.currentData()))

    def _choose_target(self) -> None:
        layout = self._sheet()
        self.settings.update({"labels/target": str(self.target.currentData())})
        self.media.blockSignals(True)
        self.media.clear()
        if layout is None:
            for key in ("hub", "standard"):
                self.media.addItem(media(key).name, key)
            saved = str(self.settings.get("labels/media"))
            self.media.setCurrentIndex(max(0, self.media.findData(saved)))
        else:
            self.media.addItem(layout.media.name, layout.media.key)
        self.media.setEnabled(layout is None)
        self.media.blockSignals(False)
        self.new_sheet.setVisible(layout is not None)
        self.slot = self._free_slot(layout)
        self._choose_media()

    def _open_templates(self) -> None:
        folder = self.template_folder
        if folder is None:
            return
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            QMessageBox.warning(self, TITLE, str(error))
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            self.status.setText(f"Your label sheet templates belong in {folder}")

    def _free_slot(self, layout: SheetLayout | None) -> int:
        if layout is None:
            return 0
        used = used_labels(str(self.settings.get("labels/used")), layout.key)
        free = [slot for slot in range(len(layout.centres)) if slot not in used]
        return free[0] if free else 0

    def _choose_slot(self, slot: int) -> None:
        self.slot = slot
        self._show()

    def _new_sheet(self) -> None:
        layout = self._sheet()
        if layout is None:
            return
        saved = str(self.settings.get("labels/used"))
        self.settings.update(
            {"labels/used": with_used_labels(saved, layout.key, frozenset())}
        )
        self.slot = 0
        self._show()

    def _remember_printer(self) -> None:
        self.settings.update({"labels/printer": self.printer.currentText()})

    def _alignment(self) -> Alignment:
        return alignment(
            str(self.settings.get("labels/alignment")),
            self.printer.currentText(),
            str(self.target.currentData()),
        )

    def _new_printer(self) -> QPrinter:
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setPrinterName(self.printer.currentText())
        return printer

    def _align(self) -> None:
        dialog = AlignmentDialog(self._alignment(), self)
        dialog.test.clicked.connect(lambda: self._print_test())
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        saved = with_alignment(
            str(self.settings.get("labels/alignment")),
            self.printer.currentText(),
            str(self.target.currentData()),
            dialog.value(),
        )
        self.settings.update({"labels/alignment": saved})

    def _print_test(self) -> None:
        printer = self._new_printer()
        if QPrintDialog(printer, self).exec() != QDialog.DialogCode.Accepted:
            return
        print_label(
            printer,
            None,
            self.design,
            sheet=self._sheet(),
            slot=self.slot,
            alignment=Alignment(),
            test=True,
        )

    def _print(self) -> None:
        if self.image is None:
            return
        printer = self._new_printer()
        dialog = QPrintDialog(printer, self)
        dialog.setWindowTitle(TITLE)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        layout = self._sheet()
        try:
            print_label(
                printer,
                self.image,
                self.design,
                sheet=layout,
                slot=self.slot,
                alignment=self._alignment(),
            )
        except OSError as error:
            QMessageBox.warning(self, TITLE, str(error))
            return

        if layout is not None:
            saved = str(self.settings.get("labels/used"))
            used = used_labels(saved, layout.key) | {self.slot}
            self.settings.update(
                {"labels/used": with_used_labels(saved, layout.key, used)}
            )
            self.slot = self._free_slot(layout)
        self.status.setText(f"Sent to {printer.printerName()}.")
        self._show()

    def _export(self) -> None:
        if self.image is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Label", "label.png", "PNG image (*.png);;PDF (*.pdf)"
        )
        if not path:
            return
        try:
            export_label(Path(path), self.image, self.design)
        except OSError as error:
            QMessageBox.warning(self, TITLE, str(error))
            return
        self.status.setText(f"Saved {Path(path).name}.")

    def _offline(self) -> bool:
        return bool(self.settings.get("metadata/provider/offline"))


class AlignmentDialog(QDialog):
    """Enter how far a test print landed from the disc's or label's centre."""

    def __init__(self, current: Alignment, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Printer Alignment")
        explanation = QLabel(
            "Print the test page on plain paper, or on a disc, lay it on the "
            "disc or label sheet, and read where the cross lies from the "
            "centre. Enter that distance: right and down are positive."
        )
        explanation.setWordWrap(True)
        self.test = QPushButton("Print Test Page...")
        self.right = _millimetres(current.x)
        self.down = _millimetres(current.y)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )

        form = QFormLayout()
        form.addRow("Move right by:", self.right)
        form.addRow("Move down by:", self.down)
        layout = QVBoxLayout(self)
        layout.addWidget(explanation)
        layout.addWidget(self.test)
        layout.addLayout(form)
        layout.addWidget(buttons)

        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

    def value(self) -> Alignment:
        # The print must move against the measured error.
        return Alignment(-self.right.value(), -self.down.value())


def print_disc_label(controller: WindowController) -> None:
    window = controller.window
    if window.closing:
        return
    for existing in window.document_windows:
        if isinstance(existing, DiscLabelWindow):
            existing.raise_()
            existing.activateWindow()
            return

    disc = controller.disc
    images = album_images(disc.artwork)
    if not images and window.cover.data:
        # A cover added by hand is shown before it is saved with the album.
        images = (LabelImage("Front cover", window.cover.data),)
    path = controller.settings.path
    folder = None if path is None else path.parent / TEMPLATE_FOLDER
    dialog = DiscLabelWindow(
        controller.settings,
        CoverArtProvider(controller.resources),
        (disc.title, disc.performer or disc.artist),
        images,
        disc.identifiers,
        sheet_templates(folder),
        folder,
        window,
    )
    window.show_document_window(dialog)


def _template_note(layout: SheetLayout) -> str:
    products = ", ".join(layout.products)
    return "\n".join(part for part in (products, layout.source) if part)


def _heading(text: str) -> QLabel:
    label = QLabel(text)
    font = label.font()
    font.setBold(True)
    label.setFont(font)
    return label


def _adjustment() -> QSlider:
    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setRange(-100, 100)
    return slider


def _colour_button(colour: str) -> QToolButton:
    button = QToolButton()
    button.setFixedSize(32, 22)
    _paint_button(button, colour)
    return button


def _paint_button(button: QToolButton, colour: str) -> None:
    button.setStyleSheet(f"background: {colour}; border: 1px solid #777;")
    button.setAccessibleName(colour)


def _millimetres(value: float) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(-10.0, 10.0)
    box.setSingleStep(0.1)
    box.setDecimals(1)
    box.setSuffix(" mm")
    box.setValue(-value)
    return box
