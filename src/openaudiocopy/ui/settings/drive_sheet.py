"""Drive Options for the loaded drive: its own values, detection and offsets.

As in EAC, every Drive Options value belongs to one drive. Without an
identified drive, the sheet edits the general values that a drive starts
from until it has its own.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QCheckBox, QComboBox, QPushButton, QRadioButton, QSpinBox

from openaudiocopy.core.layout.settings import GapAccuracy, GapMethod, GapSettings
from openaudiocopy.core.models.read_command import ReadCommand, ReadMethod, command_for
from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.devices.drive_settings import drive_values
from openaudiocopy.devices.hardware.detection.model import DriveRecord, Outcome
from openaudiocopy.devices.offsets.model import DriveOffset
from openaudiocopy.preferences.fields import SettingValue

from . import drive
from .page import SettingsPage

if TYPE_CHECKING:
    from openaudiocopy.application.offsets import OffsetDetection

    from .dialog import SettingsDialog

type Prepared = tuple[Path, bytes]
FEATURES = ("accurate_stream", "audio_cache", "c2_errors")


@dataclass(frozen=True, slots=True)
class DriveSheet:
    """What Drive Options needs from the loaded drive; None means unavailable."""

    # The drive's own values, shown over the general ones, and saving them.
    values: Mapping[str, SettingValue] = field(default_factory=dict)
    prepare_values: Callable[[Mapping[str, SettingValue]], Prepared] | None = None

    # Detect Read Features: opening it with a function that receives the
    # result when Apply is chosen; the saved detection; the features a
    # detection configures; saving a detection with the three boxes.
    # Also whether vendor commands may be tried past the lead-out.
    detect_read_features: (
        Callable[[Callable[[DriveRecord], None], bool], None] | None
    ) = None
    detection: DriveRecord | None = None
    features: Callable[[DriveRecord], SecureSettings] | None = None
    returns_c2: Callable[[DriveRecord], bool] | None = None
    prepare_detection: Callable[[DriveRecord, bool, bool, bool], Prepared] | None = None
    selectable_speeds: tuple[int, ...] | None = None
    # Examine C2 Feature: scanning the loaded disc for C2 error reports.
    examine_c2: Callable[[], None] | None = None
    # Autodetect read command now: opening it with whether vendor commands
    # are allowed and a function that receives the method Apply hands over.
    detect_read_command: Callable[[bool, Callable[[ReadMethod], None]], None] | None = (
        None
    )

    # Offsets: Configure drive offset..., the saved read offset and saving a
    # typed one. Detect read sample offset correction... opens EAC's
    # Analyzing window with the runs so far and a function receiving the
    # result Apply hands over, which OK saves whole.
    # Configure drive offset... opens with a function receiving the record it
    # saves, so this sheet shows what was saved and does not save over it.
    configure_offset: Callable[[Callable[[DriveOffset], None]], None] | None = None
    read_offset: int | None = None
    prepare_read_offset: Callable[[int], Prepared] | None = None
    # Receives the runs, Apply, and a read offset typed but not saved yet.
    detect_read_offset: (
        Callable[[list[str], Callable[[OffsetDetection], None], int | None], None]
        | None
    ) = None
    prepare_offset_record: Callable[[DriveOffset], Prepared] | None = None

    gap_settings: GapSettings | None = None
    prepare_gap_settings: Callable[[GapSettings], Prepared] | None = None

    # Writer: its saved offset and saving a typed one; writing the offset
    # test CD with a write offset; Detect Write Features, opened with a
    # function receiving the result.
    writer_offset: int | None = None
    prepare_writer_offset: Callable[[int], Prepared] | None = None
    create_offset_test_cd: Callable[[int], None] | None = None
    detect_write_features: (
        Callable[[Callable[[bool | None, bool | None], None]], None] | None
    ) = None


class DrivePages:
    """Connects the Drive Options pages to one drive's records."""

    def __init__(self, dialog: SettingsDialog, sheet: DriveSheet) -> None:
        self.dialog = dialog
        self.sheet = sheet
        self.record = sheet.detection
        # A detection applied in this sheet; saved only with OK.
        self.staged = False
        self.writer_offset_saved = sheet.writer_offset or 0
        # Detect read sample offset correction: this window's runs, and the
        # result Apply staged, saved only with OK.
        self.offset_runs: list[str] = []
        self.staged_offset: OffsetDetection | None = None
        # The read offset already saved for the drive; OK saves a different one.
        self.read_offset_saved = sheet.read_offset
        # The method Autodetect found here; saved only with OK.
        self.staged_method: ReadMethod | None = None

        pages = dialog.pages
        self.method = pages["Extraction Method"]
        self.drive = pages["Drive"]
        self.offset = pages["Offset / Speed"]
        self.writer = pages["Writer"]
        self.boxes = {key: self._check(self.method, key) for key in FEATURES}
        # Feature boxes this drive cannot use yet; choosing a mode re-enables
        # the boxes, so these are locked again after it.
        self.locked: set[str] = set()

        self._setup_features()
        self._setup_read_command()
        self._setup_offsets()
        self._setup_gaps()
        self._setup_writer()

    # Extraction Method

    def _setup_features(self) -> None:
        button = self.method.findChild(QPushButton, "detect_read_features")
        assert button is not None
        detect = self.sheet.detect_read_features
        button.setEnabled(detect is not None)
        if detect is not None:
            vendor = self._check(self.drive, "vendor_commands")
            button.clicked.connect(
                lambda: detect(self.apply_detection, vendor.isChecked())
            )
        examine_button = self.method.findChild(QPushButton, "examine_c2_feature")
        assert examine_button is not None
        examine = self.sheet.examine_c2
        examine_button.setEnabled(examine is not None)
        if examine is not None:
            examine_button.clicked.connect(examine)

        # As in EAC, C2 is read only with Accurate Stream: ticking C2 ticks
        # Accurate Stream and keeps it ticked until C2 is cleared.
        stream, c2 = self.boxes["accurate_stream"], self.boxes["c2_errors"]
        c2.toggled.connect(lambda on: on and stream.setChecked(True))
        c2.toggled.connect(lambda _on: self._apply_locks())

        identified = self.sheet.prepare_values is not None
        if self.record is not None and self.sheet.features is not None:
            self._show_features(self.sheet.features(self.record))
        elif identified:
            # Without detection only Accurate Stream can be chosen: cache
            # handling needs the cache size detection measures, and C2 is
            # offered once detection finds the drive returns it.
            for key in ("audio_cache", "c2_errors"):
                self.boxes[key].setChecked(False)
                self.boxes[key].setToolTip(
                    "Run Detect Read Features for this drive to set its features."
                )
            self.locked = {"audio_cache", "c2_errors"}
            self._unbind(("audio_cache", "c2_errors"))
        self._apply_locks()
        for radio in self.method.findChildren(QRadioButton):
            radio.toggled.connect(lambda _on: self._apply_locks())

    # Drive

    def _setup_read_command(self) -> None:
        button = self.drive.findChild(QPushButton, "autodetect_read_command")
        assert button is not None
        detect = self.sheet.detect_read_command
        button.setEnabled(detect is not None)
        if detect is None:
            return

        vendor = self._check(self.drive, "vendor_commands")
        button.clicked.connect(
            lambda: detect(vendor.isChecked(), self.apply_read_method)
        )

    def apply_read_method(self, method: ReadMethod) -> None:
        """Show Autodetect's result in the choice, as EAC does; OK saves it."""
        choice = self.drive.controls["command"]
        assert isinstance(choice, QComboBox)
        choice.setCurrentIndex(tuple(ReadCommand).index(command_for(method)))
        self.staged_method = method

    def _show_features(self, features: SecureSettings) -> None:
        """Show a detection's features; they are saved with the detection."""
        assert self.record is not None
        values = {
            "accurate_stream": not features.align_reads,
            "audio_cache": features.bypass_cache,
            "c2_errors": features.use_c2,
        }
        returns_c2 = self.sheet.returns_c2 is not None and self.sheet.returns_c2(
            self.record
        )
        self.locked = set() if returns_c2 else {"c2_errors"}
        for key, value in values.items():
            box = self.boxes[key]
            box.setChecked(value)
            box.setToolTip(
                "Detection found that this drive does not return C2 information."
                if key in self.locked
                else "Saved for this drive."
            )
        self._apply_locks()
        self.saved_features = (
            values["accurate_stream"],
            values["audio_cache"],
            values["c2_errors"],
        )
        self._unbind(FEATURES)

    def apply_detection(self, record: DriveRecord) -> None:
        """Detect Read Features' Apply: fill the sheet in, as EAC does.

        It selects Secure mode, sets the feature boxes and the speed list and,
        when detection checked it, the Overread box. Nothing is saved until OK.
        """
        if self.sheet.features is None:
            return
        previous_c2 = self.boxes["c2_errors"].isChecked()
        self.record = record
        self.staged = True
        features = self.sheet.features(record)
        self._show_features(features)
        # C2 stays as the user left it; detection never turns it on.
        returns_c2 = self.sheet.returns_c2 is not None and self.sheet.returns_c2(record)
        self.boxes["c2_errors"].setChecked(previous_c2 and returns_c2)

        secure = self.method.controls.get("secure")
        if isinstance(secure, QRadioButton):
            secure.setChecked(True)
        speeds = record.detection.selectable_speeds
        if speeds is not None:
            drive.show_selectable_speeds(self.offset, speeds.rates)
        overread = record.detection.overread
        if overread is not None and overread.outcome != Outcome.INCONCLUSIVE:
            self._check(self.offset, "overread").setChecked(
                overread.outcome == Outcome.YES
            )

    def _apply_locks(self) -> None:
        secure = self.method.controls.get("secure")
        in_secure = not isinstance(secure, QRadioButton) or secure.isChecked()
        c2 = self.boxes["c2_errors"].isChecked()
        for key, box in self.boxes.items():
            held = key == "accurate_stream" and c2
            box.setEnabled(in_secure and key not in self.locked and not held)

    # Offset / Speed

    def _setup_offsets(self) -> None:
        button = self.offset.findChild(QPushButton, "configure_offset")
        assert button is not None
        configure = self.sheet.configure_offset
        button.setEnabled(configure is not None)
        if configure is not None:
            button.clicked.connect(lambda: configure(self.offset_saved))

        detect_button = self.offset.findChild(QPushButton, "detect_offset")
        assert detect_button is not None
        detect = self.sheet.detect_read_offset
        detect_button.setEnabled(detect is not None)
        if detect is not None:
            detect_button.clicked.connect(
                lambda: detect(
                    self.offset_runs, self.offset_detected, self._typed_read_offset()
                )
            )

        if self.sheet.selectable_speeds is not None:
            drive.show_selectable_speeds(self.offset, self.sheet.selectable_speeds)

        if self.sheet.read_offset is None:
            return
        read = self.offset.controls["read_samples"]
        assert isinstance(read, QSpinBox)
        read.setValue(self.sheet.read_offset)
        # A typed read offset is saved as this drive's own; Configure drive
        # offset... finds one from AccurateRip or measures it.
        read.setToolTip("Saved for this drive.")
        self._unbind(("read_samples",))

    def _typed_read_offset(self) -> int | None:
        """A read offset typed in this sheet and not saved yet."""
        read = self.offset.controls.get("read_samples")
        if not isinstance(read, QSpinBox) or self.read_offset_saved is None:
            return None
        if read.value() == self.read_offset_saved:
            return None
        return read.value()

    def offset_saved(self, record: DriveOffset) -> None:
        """Configure drive offset saved the drive's record: show it here."""
        frames = record.frames if record.frames is not None else 0
        read = self.offset.controls["read_samples"]
        assert isinstance(read, QSpinBox)
        read.setValue(frames)
        self.read_offset_saved = frames
        self.staged_offset = None

    def offset_detected(self, found: OffsetDetection) -> None:
        """EAC's Apply: the sample offset, and Overread when the drive reads
        the edge that offset moves toward."""
        assert found.offset is not None
        if found.combined:
            # A test CD burned with no write offset measures the combined
            # offset. It fills that field and the write offset; the read
            # offset becomes the evidence the write offset came from.
            combined = self.offset.controls["combined_samples"]
            assert isinstance(combined, QSpinBox)
            combined.setValue(found.offset)
            if found.write_offset is not None and self.writer_offset.isEnabled():
                self.writer_offset.setValue(found.write_offset)
        value = found.read_to_apply
        if value is None:
            return
        read = self.offset.controls["read_samples"]
        assert isinstance(read, QSpinBox)
        read.setValue(value)
        self._check(self.offset, "overread").setChecked(found.overread_needed)
        self.staged_offset = found

    # Gap Detection

    def _setup_gaps(self) -> None:
        settings = self.sheet.gap_settings
        if settings is None:
            return
        page = self.dialog.pages["Gap Detection"]
        for key, value, choices in (
            ("method", settings.method, tuple(GapMethod)),
            ("accuracy", settings.accuracy, tuple(GapAccuracy)),
        ):
            control = page.controls[key]
            assert isinstance(control, QComboBox)
            control.setCurrentIndex(choices.index(value))

    # Writer

    def _setup_writer(self) -> None:
        offset = self.writer.findChild(QSpinBox, "writer_offset")
        assert offset is not None
        self.writer_offset = offset
        offset.setValue(self.writer_offset_saved)
        offset.setEnabled(self.sheet.prepare_writer_offset is not None)
        offset.setToolTip(
            "Saved for this drive and firmware only."
            if self.sheet.prepare_writer_offset is not None
            else "Select an identified drive to save its writer correction."
        )

        create = self.writer.findChild(QPushButton, "create_offset_test_cd")
        assert create is not None
        write_test = self.sheet.create_offset_test_cd
        create.setEnabled(write_test is not None)
        if write_test is not None:
            create.clicked.connect(lambda: write_test(offset.value()))

        features = self.writer.findChild(QPushButton, "writer_features")
        assert features is not None
        detect = self.sheet.detect_write_features
        features.setEnabled(detect is not None)
        if detect is not None:
            features.clicked.connect(lambda: detect(self.write_features_detected))

    def write_features_detected(self, cd_text: bool | None, codes: bool | None) -> None:
        """Detect Write Features ticks what the recorder reports it can write."""
        for key, value in (("write_cd_text", cd_text), ("write_codes", codes)):
            if value is not None:
                self._check(self.writer, key).setChecked(value)

    # Saving

    def prepared_files(self, values: dict[str, SettingValue]) -> list[Prepared]:
        """The drive's records to save with OK; their values leave `values`."""
        files: list[Prepared] = []
        sheet = self.sheet

        gap_values = (
            values.pop("drive/gaps/method"),
            values.pop("drive/gaps/accuracy"),
        )
        if sheet.prepare_gap_settings is not None:
            files.append(
                sheet.prepare_gap_settings(
                    GapSettings(
                        GapMethod(str(gap_values[0])), GapAccuracy(str(gap_values[1]))
                    )
                )
            )
        else:
            values["drive/gaps/method"], values["drive/gaps/accuracy"] = gap_values

        if sheet.prepare_writer_offset is not None:
            frames = self.writer_offset.value()
            if frames != self.writer_offset_saved:
                files.append(sheet.prepare_writer_offset(frames))

        if self.record is not None and sheet.prepare_detection is not None:
            chosen = tuple(self.boxes[key].isChecked() for key in FEATURES)
            if self.staged or chosen != getattr(self, "saved_features", chosen):
                files.append(sheet.prepare_detection(self.record, *chosen))

        if sheet.prepare_read_offset is not None and self.read_offset_saved is not None:
            read = self.offset.controls["read_samples"]
            assert isinstance(read, QSpinBox)
            staged = self.staged_offset
            if (
                staged is not None
                and staged.read_to_apply == read.value()
                and sheet.prepare_offset_record is not None
            ):
                # A detected offset keeps where it came from and its discs.
                files.append(sheet.prepare_offset_record(staged.record))
            elif read.value() != self.read_offset_saved:
                files.append(sheet.prepare_read_offset(read.value()))

        if sheet.prepare_values is not None:
            own = drive_values(values)
            for key in own:
                del values[key]
            if self.staged_method is not None:
                own["drive/read/method"] = self.staged_method.value
            files.append(sheet.prepare_values({**sheet.values, **own}))
        return files

    # Helpers

    @staticmethod
    def _check(page: SettingsPage, key: str) -> QCheckBox:
        control = page.controls[key]
        assert isinstance(control, QCheckBox)
        return control

    def _unbind(self, keys: tuple[str, ...]) -> None:
        for page in (self.method, self.offset):
            page.bindings = [
                binding
                for binding in page.bindings
                if binding.key.rsplit("/", 1)[-1] not in keys
            ]
