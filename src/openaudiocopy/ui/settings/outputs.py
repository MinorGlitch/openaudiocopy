"""Staged native output presets and user-selectable encoder executables."""

from dataclasses import replace
from uuid import uuid4

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QSpinBox,
    QWidget,
)

from openaudiocopy.core.models.encoding import (
    BitrateMode,
    FlacSettings,
    Mp3Settings,
    OutputPreset,
    WaveSettings,
)
from openaudiocopy.preferences import Preferences

from .page import SettingsPage


class OutputPresetsPage(SettingsPage):
    def __init__(self, settings: Preferences) -> None:
        super().__init__(settings, "encoding")
        self._presets = list(settings.output_presets)
        self._index = -1
        self.label(
            "Choose output presets for compressed extraction. "
            "Each enabled preset produces its own output folder."
        )
        self.presets = QListWidget()
        self.presets.setMaximumHeight(140)
        self.content.addWidget(self.presets)
        actions = QHBoxLayout()
        add = QPushButton("Add FLAC preset")
        add_mp3 = QPushButton("Add MP3 preset")
        self.remove = QPushButton("Remove")
        actions.addWidget(add)
        actions.addWidget(add_mp3)
        actions.addWidget(self.remove)
        actions.addStretch()
        self.content.addLayout(actions)

        self.editor = QWidget()
        form = QFormLayout(self.editor)
        self.name = QLineEdit()
        self.name.setMaxLength(128)
        self.enabled = QCheckBox("Use this output preset")
        self.codec = QLabel()
        self.level = QSpinBox()
        self.level.setRange(0, 8)
        self.mode = QComboBox()
        for mode, label in (
            (BitrateMode.VBR, "Variable bitrate (VBR)"),
            (BitrateMode.ABR, "Average bitrate (ABR)"),
            (BitrateMode.CBR, "Constant bitrate (CBR)"),
        ):
            self.mode.addItem(label, mode)
        self.bitrate = QComboBox()
        for value in (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320):
            self.bitrate.addItem(f"{value} kbps", value)
        self.quality = QSpinBox()
        self.quality.setRange(0, 9)
        self.quality.setToolTip("0 is the highest quality; 9 is the smallest file")
        self.program = QLineEdit()
        self.program.setMaxLength(4096)
        self.program.setPlaceholderText("Bundled reference FLAC encoder")
        self.browse_button = QPushButton("Browse…")
        self.bundled = QPushButton("Use bundled")
        executable = QHBoxLayout()
        executable.addWidget(self.program, 1)
        executable.addWidget(self.browse_button)
        executable.addWidget(self.bundled)
        self.tags = QCheckBox("Write metadata tags")
        self.cover = QCheckBox("Embed cover artwork")
        form.addRow("Name", self.name)
        form.addRow("", self.enabled)
        form.addRow("Codec", self.codec)
        form.addRow("Compression level", self.level)
        form.addRow("Bitrate mode", self.mode)
        form.addRow("Bitrate", self.bitrate)
        form.addRow("VBR quality", self.quality)
        form.addRow("Executable", executable)
        form.addRow("", self.tags)
        form.addRow("", self.cover)
        self.content.addWidget(self.editor)
        self.content.addSpacing(12)
        self.check("keep_wave", "Also keep uncompressed WAV files")
        workers = self.number("workers", 1, 1, 4)
        self.row("Parallel encoding jobs", workers)
        self.content.addStretch()

        self.presets.currentRowChanged.connect(self._select)
        add.clicked.connect(self._add)
        add_mp3.clicked.connect(lambda: self._add(mp3=True))
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.remove.clicked.connect(self._remove)
        self.browse_button.clicked.connect(self._browse)
        self.bundled.clicked.connect(self.program.clear)
        self._refresh()

    def _save_current(self) -> None:
        if 0 <= self._index < len(self._presets):
            preset = self._presets[self._index]
            codec_settings = preset.settings
            if isinstance(codec_settings, FlacSettings):
                codec_settings = FlacSettings(self.level.value())
            elif isinstance(codec_settings, Mp3Settings):
                codec_settings = Mp3Settings(
                    mode=BitrateMode(self.mode.currentData()),
                    bitrate_kbps=self.bitrate.currentData(),
                    vbr_quality=self.quality.value(),
                )
            self._presets[self._index] = replace(
                preset,
                name=self.name.text() if self.name.text().strip() else preset.name,
                enabled=self.enabled.isChecked(),
                executable=self.program.text(),
                settings=codec_settings,
                write_tags=self.tags.isChecked(),
                embed_cover=self.cover.isChecked(),
            )

    def output_presets(self) -> tuple[OutputPreset, ...]:
        if self._index >= 0 and not self.name.text().strip():
            raise ValueError("Output preset needs a name")
        self._save_current()
        return tuple(self._presets)

    def _refresh(self, selected: int = 0) -> None:
        self.presets.blockSignals(True)
        self.presets.clear()
        self.presets.addItems([p.name for p in self._presets])
        self.presets.blockSignals(False)
        self._index = -1
        self.presets.setCurrentRow(selected if self._presets else -1)
        self.editor.setEnabled(bool(self._presets))
        self.remove.setEnabled(bool(self._presets))

    def _select(self, index: int) -> None:
        self._save_current()
        self._index = index
        if index < 0:
            return
        preset = self._presets[index]
        flac = isinstance(preset.settings, FlacSettings)
        wave = isinstance(preset.settings, WaveSettings)
        self.name.setText(preset.name)
        self.enabled.setChecked(preset.enabled)
        if wave:
            self.codec.setText("WAV — uncompressed PCM")
        elif flac:
            self.codec.setText("FLAC")
        else:
            self.codec.setText("MP3 (LAME) — lossy audio, ID3v2.4 metadata")
        self.level.setEnabled(flac)
        self.level.setValue(
            preset.settings.compression
            if isinstance(preset.settings, FlacSettings)
            else 5
        )
        mp3 = isinstance(preset.settings, Mp3Settings)
        self.mode.setEnabled(mp3)
        if isinstance(preset.settings, Mp3Settings):
            self.mode.setCurrentIndex(self.mode.findData(preset.settings.mode))
            self.bitrate.setCurrentIndex(
                self.bitrate.findData(preset.settings.bitrate_kbps)
            )
            self.quality.setValue(preset.settings.vbr_quality)
        self._mode_changed()
        self.program.setText(preset.executable)
        self.program.setPlaceholderText(
            "Built-in WAV writer"
            if wave
            else ("Bundled LAME encoder" if mp3 else "Bundled reference FLAC encoder")
        )
        for widget in (
            self.program,
            self.browse_button,
            self.bundled,
            self.tags,
            self.cover,
        ):
            widget.setEnabled(not wave)
        self.tags.setChecked(preset.write_tags)
        self.cover.setChecked(preset.embed_cover)

    def _mode_changed(self) -> None:
        mp3 = self.mode.isEnabled()
        variable = self.mode.currentData() == BitrateMode.VBR
        selected = self.bitrate.currentData() or 192
        minimum = 64 if self.mode.currentData() == BitrateMode.CBR else 32
        self.bitrate.clear()
        for value in (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320):
            if value >= minimum:
                self.bitrate.addItem(f"{value} kbps", value)
        self.bitrate.setCurrentIndex(self.bitrate.findData(max(minimum, selected)))
        self.bitrate.setEnabled(mp3 and not variable)
        self.quality.setEnabled(mp3 and variable)

    def _add(self, *, mp3: bool = False) -> None:
        if len(self._presets) >= 16:
            return
        self._save_current()
        self._presets.append(
            OutputPreset(
                identifier=("mp3-" if mp3 else "flac-") + uuid4().hex[:8],
                name="MP3 output" if mp3 else "FLAC output",
                settings=Mp3Settings() if mp3 else FlacSettings(),
            )
        )
        self._refresh(len(self._presets) - 1)

    def _remove(self) -> None:
        if self._index >= 0:
            del self._presets[self._index]
            self._refresh()

    def _browse(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self, "Select encoder executable", self.program.text()
        )
        if filename:
            self.program.setText(filename)
