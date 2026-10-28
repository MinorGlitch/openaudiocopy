"""Application identity and acknowledgements."""

from importlib.metadata import metadata

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.ui.icons import icon
from openaudiocopy.ui.workflows.about_content import (
    ABOUT_SECTIONS,
    CREDIT_SECTIONS,
    Sections,
)
from openaudiocopy.ui.workflows.licenses import LicensesDialog


class _Paragraph(QLabel):
    """Keep rich-text links readable when the application palette changes."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self._html = html
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setWordWrap(True)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.setOpenExternalLinks(True)
        self._refresh_links()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            self._refresh_links()

    def _refresh_links(self) -> None:
        color = self.palette().color(QPalette.ColorRole.Link).name()
        self.setText(self._html.replace("<a ", f'<a style="color: {color};" '))


def _section(title: str, *paragraphs: str) -> QGroupBox:
    section = QGroupBox(title)
    layout = QVBoxLayout(section)
    layout.setContentsMargins(16, 16, 16, 16)
    layout.setSpacing(12)

    for text in paragraphs:
        layout.addWidget(_Paragraph(text))

    return section


def _page(sections: Sections) -> QScrollArea:
    content = QWidget()
    layout = QVBoxLayout(content)
    layout.setContentsMargins(12, 12, 12, 12)
    layout.setSpacing(16)

    for title, paragraphs in sections:
        layout.addWidget(_section(title, *paragraphs))

    layout.addStretch()

    scroll = QScrollArea()
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setWidget(content)
    return scroll


class AboutDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("About OpenAudioCopy")
        self.setWindowIcon(icon("openaudiocopy"))
        self.setMinimumSize(540, 420)
        self.resize(660, min(700, self.screen().availableGeometry().height() - 100))

        package = metadata("openaudiocopy")
        self._license_dialog: LicensesDialog | None = None

        logo = QLabel()
        logo.setPixmap(icon("openaudiocopy").pixmap(QSize(88, 88)))
        logo.setAccessibleName("OpenAudioCopy logo")

        name = QLabel("OpenAudioCopy")
        title_font = name.font()
        title_font.setPointSizeF(title_font.pointSizeF() * 1.7)
        title_font.setBold(True)
        name.setFont(title_font)

        release = QLabel(f"Version {package['Version']}")
        release.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        copyright_notice = QLabel(f"Copyright © 2026 {package['Author']}")
        description = QLabel("Audio CD extraction and verification.")
        description.setWordWrap(True)

        identity = QVBoxLayout()
        identity.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        identity.setSpacing(5)
        identity.addWidget(name)
        identity.addWidget(release)
        identity.addWidget(copyright_notice)
        identity.addSpacing(5)
        identity.addWidget(description)

        header = QHBoxLayout()
        header.setSpacing(20)
        header.addWidget(logo)
        header.addLayout(identity, 1)

        tabs = QTabWidget()
        tabs.addTab(_page(ABOUT_SECTIONS), "About")
        tabs.addTab(_page(CREDIT_SECTIONS), "Acknowledgements")

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        view_license = QPushButton("View License")
        third_party = QPushButton("Third-party Notices")

        footer = QHBoxLayout()
        footer.addWidget(view_license)
        footer.addWidget(third_party)
        footer.addStretch()
        footer.addWidget(buttons)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 20)
        layout.setSpacing(24)
        layout.addLayout(header)
        layout.addWidget(tabs, 1)
        layout.addLayout(footer)

        buttons.accepted.connect(self.accept)
        view_license.clicked.connect(lambda: self._show_license(third_party=False))
        third_party.clicked.connect(lambda: self._show_license(third_party=True))
        self.finished.connect(self._close_license)

    def _show_license(self, *, third_party: bool) -> None:
        if self._license_dialog is not None:
            self._license_dialog.raise_()
            self._license_dialog.activateWindow()
            return

        self._license_dialog = LicensesDialog(self, third_party=third_party)
        self._license_dialog.finished.connect(self._license_closed)
        self._license_dialog.open()

    def _license_closed(self) -> None:
        self._license_dialog = None

    def _close_license(self) -> None:
        if self._license_dialog is not None:
            self._license_dialog.reject()
