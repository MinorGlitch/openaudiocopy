"""The cover image's menu: Save Cover Image To File and Get New Image From
Metadata Provider."""

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.planning.plan import COVER_EXTENSIONS
from openaudiocopy.external.cover_art import CoverArtProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.images import inspect_image
from openaudiocopy.library.model import Artwork
from openaudiocopy.metadata.models import CoverChoice
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController

SEARCH_TITLE = "Get New Image From Metadata Provider"
PREVIEW_SIZE = 300


def _extension(data: bytes) -> str:
    try:
        return COVER_EXTENSIONS.get(inspect_image(data).media_type, "")
    except ValueError:
        return ""


def save_cover_image(controller: WindowController) -> None:
    """Write the cover's own bytes, unchanged, as EAC does; "folder" is EAC's
    proposed name."""
    data = controller.window.cover.data
    if not data:
        return
    extension = _extension(data)
    folder = Path(str(controller.settings.get("directories/path")))
    start = (
        folder / f"folder{extension}" if folder.is_dir() else Path(f"folder{extension}")
    )
    pattern = f"*{extension}" if extension else "*"
    name, _filter = QFileDialog.getSaveFileName(
        controller.window,
        "Save cover image to file",
        str(start),
        f"Image file ({pattern})",
    )
    if not name:
        return
    try:
        Path(name).write_bytes(data)
    except OSError as error:
        controller._message(
            "Save Cover Image", f"The file could not be written: {error}"
        )


class CoverSearchDialog(TaskDialog):
    """The Cover Art Archive's images for the disc's MusicBrainz releases.

    Choosing one shows it; Use This Cover replaces the cover. Unlike EAC,
    Cancel keeps the cover the disc already had.
    """

    def __init__(
        self,
        releases: tuple[str, ...],
        covers: CoverArtProvider,
        mode: FetchMode,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.releases = releases
        self.covers = covers
        self.mode = mode
        self.choices: tuple[CoverChoice, ...] = ()
        self.artwork: Artwork | None = None
        # A choice picked while another image is still downloading.
        self.waiting: int | None = None

        self.setWindowTitle(SEARCH_TITLE)

        self.list = QListWidget()
        self.list.setAccessibleName("Cover images found")
        self.preview = QLabel("No image selected")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setFixedSize(PREVIEW_SIZE, PREVIEW_SIZE)
        self.status = QLabel()
        self.status.setWordWrap(True)

        self.use_button = QPushButton("Use This Cover")
        self.use_button.setDefault(True)
        self.use_button.setEnabled(False)
        buttons = QDialogButtonBox()
        buttons.addButton(self.use_button, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)

        row = QHBoxLayout()
        row.addWidget(self.list, 1)
        row.addWidget(self.preview)
        layout = QVBoxLayout(self)
        layout.addLayout(row)
        layout.addWidget(self.status)
        layout.addWidget(buttons)

        self.list.currentRowChanged.connect(self._choose)
        self.list.itemDoubleClicked.connect(lambda _item: self._use())
        buttons.accepted.connect(self._use)
        buttons.rejected.connect(self.reject)

        self.status.setText("Looking up cover images…")
        self.runner.start(self._find)

    def _find(self, cancel: CancellationToken) -> tuple[CoverChoice, ...]:
        found: list[CoverChoice] = []
        for release in self.releases:
            found.extend(self.covers.choices(release, cancel, mode=self.mode))
        # Front covers first, as the cover shows the front.
        return tuple(sorted(found, key=lambda choice: "Front" not in choice.types))

    def _choose(self, row: int) -> None:
        if not 0 <= row < len(self.choices):
            return
        if self.busy:
            self.waiting = row
            return
        self.artwork = None
        self.use_button.setEnabled(False)
        self.status.setText("Downloading the image…")
        choice = self.choices[row]
        self.runner.start(
            lambda cancel: self.covers.fetch(choice, cancel, mode=self.mode)
        )

    def task_finished(self, result: TaskResult) -> None:
        if result.cancelled:
            return
        if result.error:
            self.status.setText(result.error)
        elif isinstance(result.value, Artwork):
            self._show(result.value)
        elif isinstance(result.value, tuple):
            self._list(result.value)
        if self.waiting is not None:
            row, self.waiting = self.waiting, None
            self._choose(row)

    def _list(self, choices: tuple[object, ...]) -> None:
        self.choices = tuple(c for c in choices if isinstance(c, CoverChoice))
        for choice in self.choices:
            kinds = ", ".join(choice.types) or choice.role
            self.list.addItem(f"{choice.label} · {kinds}")
        if not self.choices:
            self.status.setText("No cover images were found for this CD.")
            return
        self.status.setText("")
        self.list.setCurrentRow(0)

    def _show(self, artwork: Artwork) -> None:
        pixmap = QPixmap()
        if not pixmap.loadFromData(artwork.data):
            self.status.setText("The image could not be shown.")
            return
        self.artwork = artwork
        self.preview.setPixmap(
            pixmap.scaled(
                PREVIEW_SIZE,
                PREVIEW_SIZE,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        self.status.setText(f"{pixmap.width()} × {pixmap.height()}")
        self.use_button.setEnabled(True)

    def _use(self) -> None:
        if self.artwork is not None and not self.busy:
            self.accept()


def get_new_cover(controller: WindowController) -> None:
    window = controller.window
    if window.closing or controller.workspaces.busy or controller.audio_drive is None:
        return
    releases = tuple(
        dict.fromkeys(
            item.value
            for item in controller.disc.identifiers
            if item.scheme == "musicbrainz-release"
        )
    )
    if not releases:
        controller._message(
            SEARCH_TITLE,
            "Get this CD's information from MusicBrainz first. Its cover images "
            "are found through the release it matched.",
        )
        return

    offline = bool(controller.settings.get("metadata/provider/offline"))
    dialog = CoverSearchDialog(
        releases,
        CoverArtProvider(controller.resources),
        FetchMode.OFFLINE if offline else FetchMode.ONLINE,
        window,
    )
    disc = controller.disc

    def accepted() -> None:
        artwork = dialog.artwork
        if artwork is not None and controller.disc is disc:
            window.cover.set_cover(artwork.data)

    dialog.accepted.connect(accepted)
    window.show_dialog(dialog, media_id=controller.audio_drive.layout.media_id)
