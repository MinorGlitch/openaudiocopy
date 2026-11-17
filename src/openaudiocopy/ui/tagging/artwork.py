"""Edit an artwork list; load and inspect image files off the UI thread."""

from dataclasses import replace
from pathlib import Path
from typing import cast

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import AudioPicture, AudioTags
from openaudiocopy.images import MAX_IMAGE_BYTES, inspect_image
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

ROLES = (
    "Other",
    "File icon",
    "Other file icon",
    "Front cover",
    "Back cover",
    "Leaflet",
    "Media",
    "Lead artist",
    "Artist",
    "Conductor",
    "Band",
    "Composer",
    "Lyricist",
    "Recording location",
    "During recording",
    "During performance",
    "Video capture",
    "Fish",
    "Illustration",
    "Band logo",
    "Publisher logo",
)


def thumbnail(picture: AudioPicture) -> QImage:
    try:
        inspect_image(picture.data)
    except ValueError:
        # Preserve artwork that Qt cannot preview, including linked pictures.
        return QImage()
    return QImage.fromData(picture.data).scaled(
        180,
        160,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )


class ArtworkDialog(TaskDialog):
    def __init__(self, pictures: tuple[AudioPicture, ...], parent: QWidget) -> None:
        super().__init__(parent)
        self.pictures = list(pictures)
        self.thumbnails: list[QImage] = []
        self._operation = "preview"
        self._dismissed = False
        self._loading = False
        self.setWindowTitle("Artwork for Selected Files")
        self.resize(520, 460)
        self.list = QListWidget()
        self.role = QComboBox()
        self.role.addItems(ROLES)
        self.description = QLineEdit()
        self.preview = QLabel()
        self.preview.setFixedSize(180, 160)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.add = QPushButton("Add image…")
        self.remove = QPushButton("Remove selected image")
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.use = self.buttons.addButton(
            "Use artwork", QDialogButtonBox.ButtonRole.AcceptRole
        )
        form = QFormLayout()
        form.addRow("Picture type", self.role)
        form.addRow("Description", self.description)
        actions = QHBoxLayout()
        actions.addWidget(self.add)
        actions.addWidget(self.remove)
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel("This artwork list will replace artwork in the selected files.")
        )
        layout.addWidget(self.list)
        layout.addLayout(form)
        layout.addWidget(self.preview)
        layout.addLayout(actions)
        layout.addWidget(self.status)
        layout.addWidget(self.buttons)

        self.list.currentRowChanged.connect(self.selected)
        self.role.currentIndexChanged.connect(self.edited)
        self.description.textEdited.connect(self.edited)
        self.add.clicked.connect(self.choose_image)
        self.remove.clicked.connect(self.remove_image)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.refresh()
        self.loading_controls()
        QTimer.singleShot(0, self.load_previews)

    def load_previews(self) -> None:
        if self._closing or self._dismissed:
            return
        pictures = tuple(self.pictures)

        def load(cancel: CancellationToken) -> tuple[QImage, ...]:
            images = []
            for picture in pictures:
                cancel.check()
                images.append(thumbnail(picture))
            return tuple(images)

        self.runner.start(load)

    def loading_controls(self) -> None:
        self.add.setEnabled(False)
        self.use.setEnabled(False)
        self.remove.setEnabled(False)

    def refresh(self) -> None:
        self.list.clear()
        self.list.addItems(
            [
                ROLES[p.role] + (": " + p.description if p.description else "")
                for p in self.pictures
            ]
        )
        self.list.setCurrentRow(0 if self.pictures else -1)

    def selected(self, row: int) -> None:
        self._loading = True
        self.role.setEnabled(row >= 0)
        self.description.setEnabled(row >= 0)
        self.remove.setEnabled(row >= 0 and not self.busy)
        self.preview.clear()
        if row >= 0:
            picture = self.pictures[row]
            self.role.setCurrentIndex(picture.role)
            self.description.setText(picture.description)
            if row < len(self.thumbnails):
                image = self.thumbnails[row]
                if image.isNull():
                    self.preview.setText("Preview unavailable")
                else:
                    self.preview.setPixmap(QPixmap.fromImage(image))
            self.status.setText(f"{len(picture.data):,} bytes")
        else:
            self.description.clear()
        self._loading = False

    def edited(self) -> None:
        row = self.list.currentRow()
        if row < 0 or self._loading:
            return
        self.pictures[row] = replace(
            self.pictures[row],
            role=self.role.currentIndex(),
            description=self.description.text(),
        )
        self.list.item(row).setText(
            ROLES[self.pictures[row].role] + ": " + self.pictures[row].description
        )

    def remove_image(self) -> None:
        row = self.list.currentRow()
        if row >= 0 and not self.busy:
            self.pictures.pop(row)
            if row < len(self.thumbnails):
                self.thumbnails.pop(row)
            self.refresh()

    def choose_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Add artwork", "", "Images (*.png *.jpg *.jpeg *.bmp *.gif *.webp)"
        )
        if not path or self._closing:
            return
        existing = tuple(self.pictures)

        def load(cancel: CancellationToken) -> tuple[AudioPicture, QImage]:
            with Path(path).open("rb") as stream:
                data = stream.read(MAX_IMAGE_BYTES + 1)
            cancel.check()
            inspect_image(data)
            picture = AudioPicture(data)
            AudioTags(pictures=existing + (picture,))
            return picture, thumbnail(picture)

        self._operation = "add"
        self.loading_controls()
        self.runner.start(load)

    def task_finished(self, result: TaskResult) -> None:
        if result.error or result.cancelled:
            self.status.setText(result.error or "Cancelled")
        elif self._operation == "preview":
            self.thumbnails = list(cast(tuple[QImage, ...], result.value))
            self.selected(self.list.currentRow())
        else:
            picture, image = cast(tuple[AudioPicture, QImage], result.value)
            self.pictures.append(picture)
            self.thumbnails.append(image)
            self.refresh()
            self.list.setCurrentRow(len(self.pictures) - 1)
            self.preview.setPixmap(QPixmap.fromImage(image))
        self.add.setEnabled(True)
        self.use.setEnabled(True)
        self.remove.setEnabled(bool(self.pictures))

    def accept(self) -> None:
        if not self.busy and self.use.isEnabled():
            try:
                AudioTags(pictures=tuple(self.pictures))
            except ValueError as error:
                self.status.setText(str(error))
                return

            super().accept()

    def done(self, result: int) -> None:
        if self.busy:
            self.reject()
            return
        self._dismissed = True
        super().done(result)
