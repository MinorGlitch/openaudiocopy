"""Help on openaudiocopy.org: F1 opens the reference page of the window in use.

Each window's page is in the website's Window reference, its section named by
the window's title or, in an options sheet, by the tab shown.
"""

import re
from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, QUrl
from PySide6.QtGui import QDesktopServices, QKeyEvent, QKeySequence
from PySide6.QtWidgets import QApplication, QWidget

SITE = "https://openaudiocopy.org"
MANUAL = "/docs/"
REFERENCE = "/reference/"

# The reference page of each options sheet, by its category.
SETTINGS_PAGES = {
    "eac": "/reference/oac-options/",
    "drive": "/reference/drive-options/",
    "compression": "/reference/compression-options/",
    "database": "/reference/database-options/",
    "editor": "/reference/other-options/#wav-editor-options",
}

# The reference page of each other window, by its class name. A subclass is
# listed before the class it extends.
WINDOW_PAGES: dict[str, str] = {
    # Main window and its own windows
    "MainWindow": "/reference/main-window/",
    "CoverSearchDialog": "/reference/main-window/#cover-panel",
    "LyricsDialog": "/reference/cd-information/#edit-track-lyrics",
    "HardwareDialog": "/reference/menus/#oac",
    "AboutDialog": "/reference/menus/#help",
    "BetaNoticeDialog": MANUAL,
    "VirtualDiscDialog": "/start/virtual-drive/",
    "ProviderOptionsDialog": "/reference/database-options/#metadata-provider",
    "ProxyPasswordDialog": "/reference/database-options/#proxy",
    "EncoderTestDialog": "/reference/compression-options/#external-compressor-test",
    "PlaybackOptionsDialog": "/reference/other-options/#playback-options",
    "ConfigurationWizard": "/reference/other-options/#configuration-wizard",
    "ProfileImportDialog": "/reference/other-options/#import-profile",
    # CD information and the library
    "CDInformationDialog": "/reference/cd-information/#edit-cd-information",
    "TrackChooserDialog": "/reference/cd-information/#edit-extended-track-information",
    "ExtendedInformationDialog": (
        "/reference/cd-information/#edit-extended-track-information"
    ),
    "ClearInformationDialog": "/reference/cd-information/#clear-actual-cd-information",
    "MetadataDialog": "/reference/cd-information/#get-cd-information",
    "GD3Login": "/reference/cd-information/#gd3-accounts",
    "LyricsSearchDialog": "/reference/cd-information/#get-lyrics",
    "MetadataBatchDialog": "/reference/cd-information/#batch-metadata-queries",
    "SubmissionDialog": "/reference/cd-information/#submit-cd-information",
    "CdtExportDialog": "/reference/cd-information/#export-cd-text",
    "MetadataExportDialog": "/reference/cd-information/#export-cd-information",
    "LibraryExportDialog": "/reference/cd-information/#export-cd-information",
    "AccurateRipSubmissionDialog": (
        "/reference/cd-information/#submit-accuraterip-results"
    ),
    "LibraryDialog": "/reference/library-windows/#browsing-database",
    "LibraryEditDialog": "/reference/library-windows/#extended-cd-information",
    "DatabaseImportDialog": "/reference/library-windows/#import-eac-database",
    # Extraction
    "EngineExtractionDialog": "/reference/extraction-windows/#extracting-audio-data",
    "PowerWarningDialog": "/reference/extraction-windows/#when-the-extraction-ends",
    "EngineResultsDialog": "/reference/extraction-windows/#status-and-error-messages",
    "AuditionDialog": "/reference/extraction-windows/#possible-errors",
    "CopyRangeDialog": "/reference/extraction-windows/#copy-range",
    "HiddenAudioDialog": "/reference/extraction-windows/#hidden-audio-before-track-1",
    "GapSilenceDialog": "/reference/extraction-windows/#test-gaps-on-silence",
    "LayoutDiscoveryDialog": "/reference/extraction-windows/#detect-gaps",
    "DriveFeaturesDialog": "/reference/drive-options/#detect-read-features",
    "C2FeatureDialog": "/reference/drive-options/#examine-c2-feature",
    "CTDBSubmissionDialog": "/reference/oac-options/#audio-plugins",
    "OffsetDetectionDialog": (
        "/reference/drive-options/#detect-read-sample-offset-correction"
    ),
    "EmphasisDialog": "/reference/extraction-windows/#pre-emphasis",
    "ExtractionTasksDialog": "/reference/extraction-windows/#saved-extractions",
    "CompressionQueueDialog": (
        "/reference/extraction-windows/#compression-queue-control-center"
    ),
    # CD writing and copying
    "WritingWindow": "/reference/cd-layout-editor/#cd-layout-editor",
    "CueEditorDialog": "/reference/cd-layout-editor/#file-menu",
    "IndexEditDialog": "/reference/cd-layout-editor/#index-edit",
    "TrackDialog": "/reference/cd-layout-editor/#track-properties",
    "DiscInformationDialog": "/reference/cd-layout-editor/#cd-information",
    "WriteOptionsDialog": "/reference/cd-layout-editor/#cd-write-options",
    "WriteProgressDialog": "/reference/cd-layout-editor/#cd-write",
    "CdrInformationDialog": "/reference/cd-layout-editor/#cd-r-information",
    "CapacityDialog": "/reference/cd-layout-editor/#test-cd-r-capacity",
    "CopyDiscWindow": "/reference/copy-cd/#copy-audio-cd",
    "CalibrationWindow": "/reference/copy-cd/#calibrate-writer-offset",
    "OffsetMeasurementDialog": "/reference/copy-cd/#2-measure-test-disc",
    "DiscLabelWindow": "/reference/print-disc-label/#print-disc-label",
    "AlignmentDialog": "/reference/print-disc-label/#printer-alignment",
    # Audio tools
    "EditorWindow": "/reference/process-audio/#process-audio",
    "InsertSilenceDialog": "/reference/process-audio/#insert-silence",
    "DCOffsetDialog": "/reference/process-audio/#correct-dc-offset",
    "PopSettingsDialog": "/reference/process-audio/#pop-detection",
    "PopResultsDialog": "/reference/process-audio/#analyze",
    "EqualizerDialog": "/reference/process-audio/#equalize",
    "ComparisonInspector": "/reference/audio-tools/#compare-waveforms-and-spectrograms",
    "CompareAudioDialog": "/reference/audio-tools/#compare-audio-files",
    "SplitAudioDialog": "/reference/audio-tools/#split-audio-by-cue-sheet",
    "TaoImagesDialog": "/reference/audio-tools/#remove-tao-gaps",
    "TagFilesDialog": "/reference/audio-tools/#edit-tags-and-filenames",
    "ArtworkDialog": "/reference/audio-tools/#artwork-for-selected-files",
    "LoudnessDialog": "/reference/audio-tools/#replaygain",
    "TrackSetDialog": "/reference/audio-tools/#confirm-album-layout",
    "VerifyRipsDialog": "/reference/audio-tools/#verify-saved-rips",
}

# Windows one class shows for several jobs, or built without a class of their
# own, by their title.
TITLE_PAGES: dict[str, str] = {
    "Erasing CD-RW": "/reference/cd-layout-editor/#erase-cd-rw",
    "Determine CD-R Capacity": "/reference/cd-layout-editor/#test-cd-r-capacity",
    "Reading source CD": "/reference/copy-cd/#1-read-source-cd",
    "Inspect Audio": "/reference/extraction-windows/#possible-errors",
    "Record WAV": "/reference/audio-tools/#record-wav",
    "Loop Record WAV": "/reference/audio-tools/#loop-record-wav",
    "Recording Input": "/reference/audio-tools/#recording-input",
    "Loop Recording": "/reference/audio-tools/#loop-recording",
    "Compress Audio Files": "/reference/audio-tools/#compress-audio-files",
    "Decompress Audio Files": "/reference/audio-tools/#decompress-audio-files",
    "Convert for Editing": "/reference/process-audio/#convert-for-editing",
    "Paste Mix": "/reference/process-audio/#paste-mix",
    "Normalize Level": "/reference/process-audio/#normalize-level",
    "Glitch Removal": "/reference/process-audio/#glitch-removal",
    "Noise reduction": "/reference/process-audio/#noise-reduction",
    "Fade": "/reference/process-audio/#fade",
    "Gain": "/reference/process-audio/#gain",
    "Channel operations": "/reference/process-audio/#channel-operations",
    "Echo": "/reference/process-audio/#echo-phaser-and-flanger",
    "Phaser": "/reference/process-audio/#echo-phaser-and-flanger",
    "Flanger": "/reference/process-audio/#echo-phaser-and-flanger",
    "Reverb": "/reference/process-audio/#reverb",
}


def heading_anchor(text: str) -> str:
    """The anchor the website gives a heading: lower case, punctuation removed,
    each space a hyphen."""
    text = re.sub(r"[^\w\- ]", "", text.strip().lower())
    return text.replace(" ", "-")


def help_path(window: QWidget | None) -> str:
    """The website path for a window; the manual's contents when it has none."""
    if window is None:
        return MANUAL
    category = getattr(window, "category", None)
    tabs = getattr(window, "tabs", None)
    if isinstance(category, str) and category in SETTINGS_PAGES:
        page = SETTINGS_PAGES[category]
        if "#" in page or tabs is None:
            return page
        index = tabs.currentIndex()
        if index < 0:
            return page
        return f"{page}#{heading_anchor(tabs.tabText(index))}"
    page = TITLE_PAGES.get(window.windowTitle())
    if page is not None:
        return page
    for kind in type(window).__mro__:
        page = WINDOW_PAGES.get(kind.__name__)
        if page is not None:
            return page
    # A message box or picker: the page of the window it belongs to.
    parent = window.parentWidget()
    if parent is not None:
        return help_path(parent.window())
    return REFERENCE


def help_url(window: QWidget | None) -> str:
    return SITE + help_path(window)


def open_help(window: QWidget | None) -> bool:
    return QDesktopServices.openUrl(QUrl(help_url(window)))


class HelpKey(QObject):
    """The Help key in any OpenAudioCopy window, dialogs included, which the
    main window's own menu shortcut does not reach."""

    def __init__(
        self, keys: Callable[[], list[QKeySequence]], parent: QObject | None = None
    ) -> None:
        super().__init__(parent)
        self._keys = keys

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() != QEvent.Type.KeyPress or not isinstance(event, QKeyEvent):
            return False
        pressed = QKeySequence(event.keyCombination())
        exact = QKeySequence.SequenceMatch.ExactMatch
        if not any(pressed.matches(key) == exact for key in self._keys()):
            return False
        open_help(QApplication.activeWindow())
        return True
