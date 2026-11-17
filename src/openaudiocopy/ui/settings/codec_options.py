"""Codec-specific controls, kept separate from preset selection and persistence."""

from PySide6.QtWidgets import QComboBox, QFormLayout, QSpinBox, QWidget

from openaudiocopy.core.models.encoding import (
    AlacSettings,
    BitrateMode,
    FlacSettings,
    Mp3Settings,
    OpusMode,
    OpusSettings,
    WaveSettings,
)

CodecSettings = FlacSettings | Mp3Settings | AlacSettings | OpusSettings | WaveSettings


class CodecOptions(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self._settings: CodecSettings = FlacSettings()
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
        self.quality = QSpinBox()
        self.quality.setRange(0, 9)
        self.quality.setToolTip("0 is the highest quality; 9 is the smallest file")
        self.opus_mode = QComboBox()
        for mode, label in (
            (OpusMode.VBR, "Variable bitrate (VBR)"),
            (OpusMode.CONSTRAINED, "Constrained VBR"),
            (OpusMode.CBR, "Constant bitrate (CBR)"),
        ):
            self.opus_mode.addItem(label, mode)
        self.opus_bitrate = QSpinBox()
        self.opus_bitrate.setRange(6, 510)
        self.opus_bitrate.setSuffix(" kbps")
        self.complexity = QSpinBox()
        self.complexity.setRange(0, 10)
        self.complexity.setToolTip("Higher values spend more encoding time on quality")

        self.form = QFormLayout(self)
        self.form.setContentsMargins(0, 0, 0, 0)
        self.form.addRow("Compression level", self.level)
        self.form.addRow("Bitrate mode", self.mode)
        self.form.addRow("Bitrate", self.bitrate)
        self.form.addRow("VBR quality", self.quality)
        self.form.addRow("Bitrate mode", self.opus_mode)
        self.form.addRow("Bitrate", self.opus_bitrate)
        self.form.addRow("Encoding complexity", self.complexity)

        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.load(FlacSettings())

    def load(self, settings: CodecSettings) -> None:
        self._settings = settings
        for widget, visible in (
            (self.level, isinstance(settings, FlacSettings)),
            (self.mode, isinstance(settings, Mp3Settings)),
            (self.bitrate, isinstance(settings, Mp3Settings)),
            (self.quality, isinstance(settings, Mp3Settings)),
            (self.opus_mode, isinstance(settings, OpusSettings)),
            (self.opus_bitrate, isinstance(settings, OpusSettings)),
            (self.complexity, isinstance(settings, OpusSettings)),
        ):
            self.form.setRowVisible(widget, visible)
        self.setVisible(isinstance(settings, (FlacSettings, Mp3Settings, OpusSettings)))

        if isinstance(settings, FlacSettings):
            self.level.setValue(settings.compression)
        elif isinstance(settings, Mp3Settings):
            self.mode.setCurrentIndex(self.mode.findData(settings.mode))
            self._mode_changed()
            self.bitrate.setCurrentIndex(self.bitrate.findData(settings.bitrate_kbps))
            self.quality.setValue(settings.vbr_quality)
        elif isinstance(settings, OpusSettings):
            self.opus_mode.setCurrentIndex(self.opus_mode.findData(settings.mode))
            self.opus_bitrate.setValue(settings.bitrate_kbps)
            self.complexity.setValue(settings.complexity)

    def value(self) -> CodecSettings:
        if isinstance(self._settings, FlacSettings):
            return FlacSettings(compression=self.level.value())
        if isinstance(self._settings, Mp3Settings):
            return Mp3Settings(
                mode=BitrateMode(self.mode.currentData()),
                bitrate_kbps=self.bitrate.currentData(),
                vbr_quality=self.quality.value(),
            )
        if isinstance(self._settings, OpusSettings):
            return OpusSettings(
                mode=OpusMode(self.opus_mode.currentData()),
                bitrate_kbps=self.opus_bitrate.value(),
                complexity=self.complexity.value(),
            )
        return self._settings

    def _mode_changed(self) -> None:
        variable = self.mode.currentData() == BitrateMode.VBR
        selected = self.bitrate.currentData() or 192
        minimum = 64 if self.mode.currentData() == BitrateMode.CBR else 32
        self.bitrate.clear()
        for value in (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320):
            if value >= minimum:
                self.bitrate.addItem(f"{value} kbps", value)
        self.bitrate.setCurrentIndex(self.bitrate.findData(max(minimum, selected)))
        self.bitrate.setEnabled(not variable)
        self.quality.setEnabled(variable)
