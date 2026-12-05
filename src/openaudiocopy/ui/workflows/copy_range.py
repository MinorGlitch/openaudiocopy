"""Range selection with linked sliders, time fields and playback controls."""

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.units import SampleRange, SectorAddress, sector_position
from openaudiocopy.core.planning.audio import track_audio_ranges
from openaudiocopy.core.planning.selection import validate_range

FRAMES_PER_SECOND = 75
# EAC keeps the end at least this many sectors after the start.
MINIMUM_SECTORS = 50


def format_position(frames: int) -> str:
    """EAC's h:mm:ss.ff; negative before a track's INDEX 01."""
    sign = "−" if frames < 0 else ""
    seconds, frame = divmod(abs(frames), FRAMES_PER_SECOND)
    minutes, second = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{sign}{hours}:{minute:02d}:{second:02d}.{frame:02d}"


class TimePositionEditor(QWidget):
    changed = Signal(int)

    def __init__(self, maximum: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self.maximum = maximum
        self.minutes = QSpinBox()
        self.minutes.setRange(0, maximum // (60 * FRAMES_PER_SECOND))
        self.minutes.setSuffix(" min")

        self.seconds = QSpinBox()
        self.seconds.setRange(0, 59)
        self.seconds.setSuffix(" sec")

        self.frames = QSpinBox()
        self.frames.setRange(0, FRAMES_PER_SECOND - 1)
        self.frames.setSuffix(" frames")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        for widget in (self.minutes, self.seconds, self.frames):
            layout.addWidget(widget)
            widget.valueChanged.connect(self._changed)

    @property
    def position(self) -> int:
        return (
            self.minutes.value() * 60 + self.seconds.value()
        ) * 75 + self.frames.value()

    def set_position(self, position: int) -> None:
        position = max(0, min(self.maximum, position))
        seconds, frame = divmod(position, FRAMES_PER_SECOND)
        minute, second = divmod(seconds, 60)

        for widget, value in (
            (self.minutes, minute),
            (self.seconds, second),
            (self.frames, frame),
        ):
            with QSignalBlocker(widget):
                widget.setValue(value)

    def _changed(self) -> None:
        position = min(self.position, self.maximum)
        self.set_position(position)
        self.changed.emit(position)


class RangePositionGroup(QGroupBox):
    changed = Signal(int)

    def __init__(self, title: str, maximum: int, parent: QWidget | None = None) -> None:
        super().__init__(title, parent)

        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, maximum)

        self.block = QSpinBox()
        self.block.setRange(0, maximum)
        self.time = TimePositionEditor(maximum)

        self.snap_track = QPushButton("Snap Track")
        self.snap_gap = QPushButton("Snap Gap")
        self.snap_gap.setEnabled(False)
        self.snap_gap.setToolTip("Snap to a detected gap boundary.")

        self.track = QLabel("1")
        self.relative_time = QLabel(format_position(0))
        # The other end's limit, kept by the dialog: EAC's minimum range.
        self.lowest = 0
        self.highest = maximum

        grid = QGridLayout(self)
        grid.addWidget(self.slider, 0, 0, 1, 8)
        grid.addWidget(QLabel("Block :"), 1, 0)
        grid.addWidget(self.block, 1, 1)
        grid.addWidget(QLabel("Track :"), 1, 2)
        grid.addWidget(self.track, 1, 3)
        grid.addWidget(QLabel("Relative Timepos :"), 1, 4)
        grid.addWidget(self.relative_time, 1, 5)
        grid.addWidget(self.snap_gap, 1, 6)
        grid.addWidget(self.snap_track, 1, 7)
        grid.addWidget(self.time, 2, 0, 1, 6)

        self.slider.valueChanged.connect(self.set_position)
        self.block.valueChanged.connect(self.set_position)
        self.time.changed.connect(self.set_position)

    @property
    def position(self) -> int:
        return self.slider.value()

    def set_position(self, position: int) -> None:
        position = max(self.lowest, min(self.highest, position))
        with QSignalBlocker(self.slider), QSignalBlocker(self.block):
            self.slider.setValue(position)
            self.block.setValue(self.slider.value())

        self.time.set_position(self.slider.value())
        self.changed.emit(self.position)


class CopyRangeDialog(QDialog):
    """Edit inclusive sector endpoints; consumers receive a half-open interval."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        total_frames: int = 60 * 60 * FRAMES_PER_SECOND,
        track_boundaries: tuple[int, ...] = (),
        disc_layout: DiscLayout | None = None,
    ) -> None:
        if disc_layout is not None:
            total_frames = int(disc_layout.lead_out)
            track_boundaries = tuple(
                int(t.start) for t in disc_layout.tracks if t.kind == TrackKind.AUDIO
            )
        if total_frames < 1:
            raise ValueError("total_frames must be positive")

        super().__init__(parent)

        self.setWindowTitle("Copy Range")
        self.resize(760, 350)
        self.total_frames = total_frames
        self.disc_layout = disc_layout
        self.track_boundaries = tuple(
            sorted({0, *(p for p in track_boundaries if 0 <= p < total_frames)})
        )

        layout = QVBoxLayout(self)
        self.start_position = RangePositionGroup(
            "Select Start Position", total_frames - 1
        )
        self.end_position = RangePositionGroup("Select End Position", total_frames - 1)
        layout.addWidget(self.start_position)
        layout.addWidget(self.end_position)

        summary = QGridLayout()
        summary.addWidget(QLabel("Play Position :"), 0, 0)
        self.play_position = QLabel("—")
        summary.addWidget(self.play_position, 0, 1)
        summary.addWidget(QLabel("Total Length :"), 0, 2)

        self.total_length = QLabel()
        summary.addWidget(self.total_length, 0, 3)
        summary.addWidget(QLabel("Track :"), 1, 0)
        self.play_track = QLabel("—")
        summary.addWidget(self.play_track, 1, 1)
        summary.addWidget(QLabel("Total Space Required :"), 1, 2)

        self.total_space = QLabel()
        summary.addWidget(self.total_space, 1, 3)
        summary.addWidget(QLabel("Relative Timepos :"), 2, 0)
        self.play_relative = QLabel("—")
        summary.addWidget(self.play_relative, 2, 1)
        layout.addLayout(summary)

        self.validation = QLabel()
        layout.addWidget(self.validation)

        actions = QHBoxLayout()

        self.play_button = QPushButton("Play")
        self.pause_button = QPushButton("Pause")
        self.stop_button = QPushButton("Stop")
        # EAC's scan toggles: while on, playback jumps through the range.
        self.scan_back = QPushButton("Scan back")
        self.scan_forward = QPushButton("Scan forward")
        for button in (self.scan_back, self.scan_forward):
            button.setCheckable(True)
        for button in (
            self.play_button,
            self.pause_button,
            self.stop_button,
            self.scan_back,
            self.scan_forward,
        ):
            actions.addWidget(button)
            button.setEnabled(False)

        actions.addStretch()

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        actions.addWidget(self.buttons)
        layout.addLayout(actions)

        self.start_position.changed.connect(self._keep_minimum)
        self.end_position.changed.connect(self._keep_minimum)
        self.start_position.changed.connect(self._update_summary)
        self.end_position.changed.connect(self._update_summary)
        self.start_position.snap_track.clicked.connect(self._snap_start)
        self.end_position.snap_track.clicked.connect(self._snap_end)

        self.start_snaps = self.track_boundaries
        self.end_snaps = tuple(
            p - 1 for p in (*self.track_boundaries[1:], total_frames)
        )
        self.gap_snaps: tuple[int, ...] = ()
        if disc_layout is not None:
            audio = tuple(t for t in disc_layout.tracks if t.kind == TrackKind.AUDIO)
            self.start_snaps = tuple(t.start for t in audio)
            if disc_layout.tracks[0].kind == TrackKind.AUDIO:
                self.start_snaps = (0, *self.start_snaps)
            self.end_snaps = tuple(t.end - 1 for t in audio)
            self.gap_snaps = tuple(
                track_audio_ranges(disc_layout, t, GapPolicy.NEXT).output.end // 588
                for t in audio
            )
            first_start, first_end = disc_layout.audio_regions()[0]
            self.end_position.set_position(first_end - 1)
            self.start_position.set_position(max(0, first_start))
        else:
            self.end_position.set_position(total_frames - 1)
        self._keep_minimum()

        for group in (self.start_position, self.end_position):
            group.snap_gap.setEnabled(bool(self.gap_snaps))
        self.start_position.snap_gap.clicked.connect(
            lambda: self._snap(self.start_position, self.gap_snaps)
        )
        self.end_position.snap_gap.clicked.connect(
            lambda: self._snap(self.end_position, tuple(p - 1 for p in self.gap_snaps))
        )
        self._update_summary()

    @property
    def selected_range(self) -> tuple[int, int]:
        return self.start_position.position, self.end_position.position + 1

    @property
    def selection_error(self) -> str:
        start, end = self.selected_range
        if end <= start:
            return "The end position must be at or after the start position."
        if self.disc_layout is not None:
            try:
                validate_range(
                    self.disc_layout,
                    SampleRange(
                        sector_position(SectorAddress(start)),
                        sector_position(SectorAddress(end)),
                    ),
                )
            except ValueError as error:
                return str(error)
        return ""

    def _keep_minimum(self) -> None:
        """Each end stops MINIMUM_SECTORS short of the other, as in EAC."""
        start, end = self.start_position, self.end_position
        start.highest = max(0, end.position - MINIMUM_SECTORS)
        end.lowest = min(end.slider.maximum(), start.position + MINIMUM_SECTORS)

    def _snap(self, group: RangePositionGroup, points: tuple[int, ...]) -> None:
        if points:
            group.set_position(min(points, key=lambda p: abs(p - group.position)))

    def _snap_start(self) -> None:
        self._snap(self.start_position, self.start_snaps)

    def _snap_end(self) -> None:
        self._snap(self.end_position, self.end_snaps)

    def _update_summary(self) -> None:
        start, end = self.selected_range
        error = self.selection_error
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not error)
        self.validation.setText(error)
        duration = max(0, end - start)
        self.total_length.setText(format_position(duration))
        self.total_space.setText(f"{duration * 2352 / (1024 * 1024):.2f} MB")

        for group in (self.start_position, self.end_position):
            if self.disc_layout is None:
                index = max(
                    i
                    for i, p in enumerate(self.track_boundaries)
                    if p <= group.position
                )
                number, origin = index + 1, self.track_boundaries[index]
            else:
                track = next(
                    (
                        t
                        for t in reversed(self.disc_layout.tracks)
                        if t.pregap_start <= group.position < t.end
                    ),
                    None,
                )
                if track is None or track.kind != TrackKind.AUDIO:
                    group.track.setText("—")
                    group.relative_time.setText("—")
                    continue
                number, origin = track.number, track.start
            group.track.setText(str(number))
            group.relative_time.setText(format_position(group.position - origin))

    def set_play_position(self, sector: int) -> None:
        self.play_position.setText(format_position(sector))
        if self.disc_layout is None:
            return
        track = next(
            (
                t
                for t in reversed(self.disc_layout.tracks)
                if t.pregap_start <= sector < t.end and t.kind == TrackKind.AUDIO
            ),
            None,
        )
        if track is None:
            self.play_track.setText("—")
            self.play_relative.setText("—")
            return
        self.play_track.setText(str(track.number))
        self.play_relative.setText(format_position(sector - int(track.start)))

    def accept(self) -> None:
        if not self.selection_error:
            super().accept()
