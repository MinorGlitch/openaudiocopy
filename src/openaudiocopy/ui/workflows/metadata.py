"""Cancellable lookup, candidate review, artwork preview and explicit acceptance."""

from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.metadata import MetadataService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.external.http import TransportError
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.model import Artwork, DiscRecord
from openaudiocopy.metadata.errors import (
    MetadataConfigurationError,
    MetadataLookupError,
)
from openaudiocopy.metadata.models import (
    ArtworkProvider,
    CoverChoice,
    LookupResult,
    MetadataCandidate,
)
from openaudiocopy.metadata.providers import provider_info
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult
from openaudiocopy.ui.widgets.metadata_results import MetadataPreview, MetadataResults
from openaudiocopy.ui.widgets.metadata_review import MetadataReview

from .metadata_state import MetadataDraft


class MetadataDialog(TaskDialog):
    def __init__(
        self,
        layout: DiscLayout,
        current: DiscRecord,
        service: MetadataService | None,
        artwork: ArtworkProvider,
        parent: QWidget | None = None,
        *,
        source_id: str,
        can_apply: Callable[[], bool],
        offline: bool = False,
    ) -> None:
        super().__init__(parent)
        self.layout_snapshot, self.current = layout, current
        self.service, self.artwork_provider = service, artwork
        self.source_id = source_id
        self.fetch_mode = FetchMode.OFFLINE if offline else FetchMode.ONLINE
        self.can_apply = can_apply
        self.candidates: tuple[MetadataCandidate, ...] = ()
        self._candidate_index = -1
        self._drafts: dict[int, MetadataDraft] = {}
        self.cover_choices: tuple[CoverChoice, ...] = ()
        self.selected_artwork: Artwork | None = None
        self.saved_artwork: tuple[Artwork, ...] = ()
        self.accepted_record: DiscRecord | None = None
        self.stage = ""
        self.setWindowTitle(f"Get CD Information · {provider_info(source_id).name}")
        self.resize(1000, 800)

        self.status = QLabel("Finding CD information…")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.retry = QPushButton("Retry")
        self.retry.setAutoDefault(False)
        self.retry.hide()
        self.releases = MetadataResults()
        self.preview = MetadataPreview()
        self.review = MetadataReview()
        self.use_all = QPushButton("Use all proposed values")
        self.covers = QComboBox()
        self.find_covers = QPushButton("Find covers")
        self.preview_cover = QPushButton("Preview selected cover")
        self.picture = QLabel("No cover selected")
        self.picture.setFixedSize(180, 180)
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.use_cover = QCheckBox("Use this image as the front cover")
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Apply
            | QDialogButtonBox.StandardButton.Cancel
        )

        layout_box = QVBoxLayout(self)
        status_row = QHBoxLayout()
        status_row.addWidget(self.status, 1)
        status_row.addWidget(self.retry)
        layout_box.addLayout(status_row)
        sections = QSplitter(Qt.Orientation.Vertical)
        sections.setChildrenCollapsible(False)
        sections.addWidget(self.releases)
        sections.addWidget(self.preview)
        review_panel = QWidget()
        review_layout = QVBoxLayout(review_panel)
        review_layout.setContentsMargins(0, 0, 0, 0)
        review_layout.addWidget(QLabel("Changes to apply"))
        review_layout.addWidget(self.review)
        review_layout.addWidget(self.use_all)
        sections.addWidget(review_panel)
        sections.setSizes([150, 180, 230])
        layout_box.addWidget(sections, 1)
        cover_row = QHBoxLayout()
        controls = QVBoxLayout()
        for widget in (
            self.find_covers,
            self.covers,
            self.preview_cover,
            self.use_cover,
        ):
            controls.addWidget(widget)
        controls.addStretch()
        cover_row.addLayout(controls)
        cover_row.addWidget(self.picture)
        layout_box.addLayout(cover_row)
        layout_box.addWidget(self.buttons)
        if source_id == "cdtext":
            self.releases.setAccessibleName("CD-Text languages")
            language_header = self.releases.horizontalHeaderItem(7)
            assert language_header is not None
            language_header.setText("Language")
            for column in range(2, 7):
                self.releases.hideColumn(column)
            header = self.releases.horizontalHeader()
            header.setStretchLastSection(False)
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(7, QHeaderView.ResizeMode.ResizeToContents)
            self.preview.details.setText("Choose the language to review.")
            for widget in (
                self.find_covers,
                self.covers,
                self.preview_cover,
                self.use_cover,
                self.picture,
            ):
                widget.hide()

        self.retry.clicked.connect(lambda: self.start(refresh=True))
        self.releases.candidate_selected.connect(self._candidate_changed)
        self.use_all.clicked.connect(self.review.select_all)
        self.find_covers.clicked.connect(self._find_covers)
        self.preview_cover.clicked.connect(self._preview_cover)
        self.buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(
            self.apply
        )
        self.buttons.rejected.connect(self.reject)
        self._controls()

    @property
    def selected_candidate(self) -> MetadataCandidate | None:
        if 0 <= self._candidate_index < len(self.candidates):
            return self.candidates[self._candidate_index]
        return None

    def _set_candidates(self, candidates: tuple[MetadataCandidate, ...]) -> None:
        self._candidate_index = -1
        self._drafts.clear()
        self.candidates = candidates
        self.review.clear_review()
        self.preview.populate(None)
        self._clear_artwork()
        self.releases.populate(candidates)

    def _controls(self) -> None:
        idle = not self.busy
        candidate = self.selected_candidate
        self.releases.setEnabled(idle)
        for widget in (self.review, self.use_all, self.preview):
            widget.setEnabled(idle and candidate is not None)
        self.retry.setEnabled(idle and self.service is not None)
        self.find_covers.setEnabled(
            idle
            and candidate is not None
            and provider_info(self.source_id).online
            and bool(candidate.release_id)
        )
        self.covers.setEnabled(idle and bool(self.cover_choices))
        self.preview_cover.setEnabled(idle and bool(self.cover_choices))
        self.use_cover.setEnabled(idle and self.selected_artwork is not None)
        self.buttons.button(QDialogButtonBox.StandardButton.Apply).setEnabled(
            idle and candidate is not None
        )

    def start(self, *, refresh: bool = False) -> None:
        if self.busy:
            return
        service = self.service
        if service is None:
            self.status.setText("Choose an available provider in the main toolbar.")
            return
        self.retry.hide()
        self.stage = "lookup"
        mode = self.fetch_mode
        if refresh and mode == FetchMode.ONLINE:
            mode = FetchMode.REFRESH
        self.status.setText("Finding CD information…")
        self._request(
            lambda cancel: service.lookup(
                self.layout_snapshot,
                self.current,
                cancel,
                mode=mode,
            )
        )
        self._controls()

    def _request(self, operation: Callable[[CancellationToken], object]) -> None:
        name = provider_info(self.source_id).name
        offline = self.fetch_mode == FetchMode.OFFLINE
        stage = self.stage

        def run(cancel: CancellationToken) -> object:
            try:
                return operation(cancel)
            except MetadataConfigurationError:
                raise
            except TransportError as error:
                if offline:
                    message = (
                        "This information is not available offline. "
                        "Connect to the internet and try again."
                    )
                elif stage == "lookup":
                    message = (
                        f"{name} is unavailable right now. Please try again later."
                    )
                else:
                    message = (
                        "Artwork is unavailable right now. Please try again later."
                    )
                raise MetadataLookupError(message) from error
            except ValueError as error:
                if self.source_id == "cdtext":
                    raise MetadataLookupError(
                        "The disc information could not be read. Try reading it again."
                    ) from error
                message = (
                    "The provider returned CD information that could not be read. "
                    "Try another provider or search again later."
                    if stage == "lookup"
                    else "This artwork could not be loaded. Choose another image."
                )
                raise MetadataLookupError(message) from error

        self.runner.start(run)

    def _clear_artwork(self) -> None:
        self.selected_artwork = None
        self.saved_artwork = ()
        self.cover_choices = ()
        self.covers.clear()
        self.use_cover.setChecked(False)
        self.use_cover.setText("Use this image as the front cover")
        self.picture.setText("No cover selected")

    def _remember_draft(self) -> None:
        if self.selected_candidate is not None:
            self._drafts[self._candidate_index] = MetadataDraft(
                edits=self.review.draft(),
                cover_choices=self.cover_choices,
                cover_index=self.covers.currentIndex(),
                selected_artwork=self.selected_artwork,
                saved_artwork=self.saved_artwork,
                use_cover=self.use_cover.isChecked(),
            )

    def _restore_draft(self, draft: MetadataDraft) -> None:
        self.review.restore(draft.edits)
        self.cover_choices = draft.cover_choices
        self.covers.addItems([choice.label for choice in draft.cover_choices])
        self.covers.setCurrentIndex(draft.cover_index)
        if draft.selected_artwork is not None:
            self._show_cover(draft.selected_artwork, saved_artwork=draft.saved_artwork)
        self.use_cover.setChecked(draft.use_cover)

    def _candidate_changed(self, index: int) -> None:
        if index == self._candidate_index:
            return
        self._remember_draft()
        self._candidate_index = index
        self._clear_artwork()
        candidate = self.selected_candidate
        self.preview.populate(candidate)
        if candidate is not None:
            record = candidate.record
            self.review.populate(self.current, record)
            draft = self._drafts.get(index)
            if draft is not None:
                self._restore_draft(draft)
            elif record.artwork:
                front = next(
                    (image for image in record.artwork if image.role == "front"),
                    record.artwork[0],
                )
                self._show_cover(front, saved_artwork=record.artwork)
        else:
            self.review.clear_review()
        self._controls()

    def _find_covers(self) -> None:
        candidate = self.selected_candidate
        if self.busy or candidate is None or not candidate.release_id:
            return
        release = candidate.release_id
        mode = self.fetch_mode
        self.stage = "covers"
        self.status.setText("Looking up cover artwork…")
        self._request(
            lambda cancel: self.artwork_provider.choices(release, cancel, mode=mode)
        )
        self._controls()

    def _preview_cover(self) -> None:
        index = self.covers.currentIndex()
        if (
            self.busy
            or self.selected_candidate is None
            or not 0 <= index < len(self.cover_choices)
        ):
            return
        choice = self.cover_choices[index]
        mode = self.fetch_mode
        self.stage = "image"
        self.status.setText("Downloading selected artwork…")
        self._request(
            lambda cancel: self.artwork_provider.fetch(choice, cancel, mode=mode)
        )
        self._controls()

    def _show_cover(
        self, artwork: Artwork, *, saved_artwork: tuple[Artwork, ...] = ()
    ) -> None:
        image = QPixmap()
        if not image.loadFromData(artwork.data):
            self.status.setText("This image cannot be previewed.")
            return
        self.selected_artwork = artwork
        self.saved_artwork = saved_artwork
        self.use_cover.setText(
            f"Use saved artwork ({len(saved_artwork)} image(s))"
            if saved_artwork
            else "Use this image as the front cover"
        )
        self.picture.setPixmap(
            image.scaled(
                180,
                180,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        self.use_cover.setChecked(not self.current.artwork)

    def apply(self) -> None:
        candidate = self.selected_candidate
        if self.busy or candidate is None:
            return
        if not self.can_apply():
            self.status.setText(
                "The CD or its information changed while this window was open. "
                "Close it and search again."
            )
            return
        try:
            record = self.review.selected_record(self.current, candidate.record)
            library_id = candidate.library_id
            if library_id is not None:
                record = replace(record, identifier=library_id)
            if self.use_cover.isChecked() and self.selected_artwork is not None:
                record = replace(
                    record,
                    artwork=self.saved_artwork
                    or (
                        replace(self.selected_artwork, role="front"),
                        *(a for a in record.artwork if a.role != "front"),
                    ),
                )
        except ValueError as error:
            self.status.setText(str(error))
            return
        self.stage = "save"
        self.committing = True
        self.status.setText("Updating CD information…")
        service = self.service
        assert service is not None
        self.runner.start(lambda cancel: service.save(record, cancel))
        self._controls()

    def task_finished(self, result: TaskResult) -> None:
        if result.error or result.cancelled:
            self.committing = False
            message = result.error
            if result.error and self.stage == "save":
                message = "CD information could not be saved. Please try again."
            self.status.setText(message or "Cancelled.")
            self.retry.setVisible(self.stage == "lookup")
        elif self.stage == "lookup" and isinstance(result.value, LookupResult):
            candidates = result.value.candidates
            if self.source_id == "cdtext":
                message = result.value.description
                if len(candidates) > 1:
                    message += "\nChoose a language to review its CD information."
                elif candidates:
                    message += "\nReview the information read from this disc."
            elif len(candidates) > 1:
                message = f"{len(candidates)} matching releases. Choose one to review."
            elif candidates:
                message = "One matching release. Review its CD information."
            else:
                message = "No matching CD information was found."
            self.status.setText(message)
            self._set_candidates(candidates)
        elif self.stage == "covers" and isinstance(result.value, tuple):
            if not all(isinstance(choice, CoverChoice) for choice in result.value):
                raise TypeError("Invalid artwork listing")
            self.cover_choices = result.value
            self.covers.clear()
            self.covers.addItems([choice.label for choice in self.cover_choices])
            self.status.setText(f"{len(self.cover_choices)} cover image(s) available.")
        elif self.stage == "image" and isinstance(result.value, Artwork):
            self._show_cover(result.value)
            self.status.setText(
                "Artwork downloaded. Select whether to use it as the front cover."
            )
        elif self.stage == "save" and isinstance(result.value, DiscRecord):
            self.accepted_record = result.value
            self.accept()
            return
        else:
            raise TypeError("Invalid metadata workflow result")
        self._controls()
