"""Codec-specific controls, kept separate from preset selection and persistence."""

from contextlib import suppress

from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QRadioButton,
    QSpinBox,
    QWidget,
)

from openaudiocopy.core.encoding.command_line import PLACEHOLDERS
from openaudiocopy.core.encoding.command_templates import TEMPLATES, template_for
from openaudiocopy.core.models.encoding import (
    LAME_DEFAULT_QUALITY,
    MP3_BITRATES,
    BitrateMode,
    CodecSettings,
    CommandSettings,
    FlacSettings,
    Mp3ChannelMode,
    Mp3Settings,
    OpusMode,
    OpusSettings,
)

PLACEHOLDER_HELP = (
    "Placeholders: "
    + ", ".join(f"%{name}%" for name in PLACEHOLDERS)
    + ". Text between two %ishigh%, %islow%, %hascover%, %haslyrics% or "
    "%crcenabled% markers is used only when that holds. %% is a percent sign."
)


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
        # EAC's LAME options.
        self.channel_mode = QComboBox()
        for channel_mode, label in (
            (Mp3ChannelMode.STEREO, "Stereo"),
            (Mp3ChannelMode.JOINT, "Joint Stereo"),
            (Mp3ChannelMode.DUAL, "Dual Channel"),
            (Mp3ChannelMode.MONO, "Force Mono"),
        ):
            self.channel_mode.addItem(label, channel_mode)
        self.lame_quality = QComboBox()
        for value in range(10):
            label = str(value)
            if value == 0:
                label += " (best, slowest)"
            elif value == LAME_DEFAULT_QUALITY:
                label += " (LAME default)"
            elif value == 9:
                label += " (fastest)"
            self.lame_quality.addItem(label, value)
        self.lame_quality.setToolTip(
            "How hard LAME works on each frame (-q). The bitrate or VBR quality "
            "sets the file size."
        )
        self.max_bitrate = QComboBox()
        for value in MP3_BITRATES:
            self.max_bitrate.addItem(f"{value} kbps", value)
        self.mp3_crc = QCheckBox("Insert CRC checksum")
        self.xing = QCheckBox("Write Xing VBR header on VBR encoding")
        self.xing.setChecked(True)
        self.xing.setEnabled(False)
        self.xing.setToolTip(
            "Always written: it holds the encoder delay and padding that keep the "
            "MP3 gapless and let OpenAudioCopy check its length. A command-line "
            "encoder can write without it."
        )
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

        # EAC's External Compression controls, for a command-line encoder.
        self.scheme = QComboBox()
        for template in TEMPLATES:
            self.scheme.addItem(template.name, template.key)
        self.scheme.setToolTip(
            "Fills in the extension and command line for this encoder; both "
            "stay editable."
        )
        self.extension = QLineEdit()
        self.extension.setMaxLength(7)
        self.extension.setMaximumWidth(80)
        self.arguments = QLineEdit()
        self.arguments.setMaxLength(4096)
        self.arguments.setToolTip(PLACEHOLDER_HELP)
        self.command_bitrate = QSpinBox()
        self.command_bitrate.setRange(8, 1411)
        self.command_bitrate.setSuffix(" kbps")
        self.command_bitrate.setToolTip("The value of %bitrate%")
        self.high_quality = QRadioButton("High quality")
        self.low_quality = QRadioButton("Low quality")
        quality_group = QButtonGroup(self)
        quality_group.addButton(self.high_quality)
        quality_group.addButton(self.low_quality)
        quality = QWidget()
        quality_row = QHBoxLayout(quality)
        quality_row.setContentsMargins(0, 0, 0, 0)
        quality_row.addWidget(self.high_quality)
        quality_row.addWidget(self.low_quality)
        quality_row.addStretch()
        self.quality_row = quality
        self.crc = QCheckBox("Use CRC check")
        self.crc.setToolTip("Turns on text between %crcenabled% markers")
        self.check_exit_code = QCheckBox("Check for external programs return code")
        self.check_exit_code.setToolTip(
            "A nonzero exit code fails the file, showing the command line used. "
            "This is the only check of the encoder's output."
        )

        self.form = QFormLayout(self)
        self.form.setContentsMargins(0, 0, 0, 0)
        self.form.addRow("Compression level", self.level)
        self.form.addRow("Output mode", self.channel_mode)
        self.form.addRow("Quality", self.lame_quality)
        self.form.addRow("Bitrate mode", self.mode)
        self.form.addRow("Bitrate", self.bitrate)
        self.form.addRow("VBR quality", self.quality)
        self.form.addRow("Maximum VBR bitrate", self.max_bitrate)
        self.form.addRow("", self.mp3_crc)
        self.form.addRow("", self.xing)
        self.form.addRow("Bitrate mode", self.opus_mode)
        self.form.addRow("Bitrate", self.opus_bitrate)
        self.form.addRow("Encoding complexity", self.complexity)
        self.form.addRow("Parameter passing scheme", self.scheme)
        self.form.addRow("Use file extension", self.extension)
        self.form.addRow("Additional command-line options", self.arguments)
        self.form.addRow("Bit rate", self.command_bitrate)
        self.form.addRow("", self.quality_row)
        self.form.addRow("", self.crc)
        self.form.addRow("", self.check_exit_code)

        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.scheme.activated.connect(self._scheme_chosen)
        self.load(FlacSettings())

    def load(self, settings: CodecSettings) -> None:
        self._settings = settings
        for widget, visible in (
            (self.level, isinstance(settings, FlacSettings)),
            *(
                (widget, isinstance(settings, Mp3Settings))
                for widget in self._mp3_widgets()
            ),
            (self.opus_mode, isinstance(settings, OpusSettings)),
            (self.opus_bitrate, isinstance(settings, OpusSettings)),
            (self.complexity, isinstance(settings, OpusSettings)),
        ):
            self.form.setRowVisible(widget, visible)
        for widget in self._command_widgets():
            self.form.setRowVisible(widget, isinstance(settings, CommandSettings))
        self.setVisible(
            isinstance(
                settings, (FlacSettings, Mp3Settings, OpusSettings, CommandSettings)
            )
        )

        if isinstance(settings, FlacSettings):
            self.level.setValue(settings.compression)
        elif isinstance(settings, Mp3Settings):
            self.mode.setCurrentIndex(self.mode.findData(settings.mode))
            self._mode_changed()
            self.bitrate.setCurrentIndex(self.bitrate.findData(settings.bitrate_kbps))
            self.quality.setValue(settings.vbr_quality)
            self.channel_mode.setCurrentIndex(
                self.channel_mode.findData(settings.channel_mode)
            )
            self.lame_quality.setCurrentIndex(
                self.lame_quality.findData(settings.quality)
            )
            self.max_bitrate.setCurrentIndex(
                self.max_bitrate.findData(settings.max_bitrate_kbps)
            )
            self.mp3_crc.setChecked(settings.crc)
        elif isinstance(settings, OpusSettings):
            self.opus_mode.setCurrentIndex(self.opus_mode.findData(settings.mode))
            self.opus_bitrate.setValue(settings.bitrate_kbps)
            self.complexity.setValue(settings.complexity)
        elif isinstance(settings, CommandSettings):
            self.scheme.setCurrentIndex(self.scheme.findData(settings.scheme))
            self.extension.setText(settings.extension)
            self.arguments.setText(settings.arguments)
            self.command_bitrate.setValue(settings.bitrate_kbps)
            self.high_quality.setChecked(settings.high_quality)
            self.low_quality.setChecked(not settings.high_quality)
            self.crc.setChecked(settings.crc)
            self.check_exit_code.setChecked(settings.check_exit_code)

    def _mp3_widgets(self) -> tuple[QWidget, ...]:
        return (
            self.channel_mode,
            self.lame_quality,
            self.mode,
            self.bitrate,
            self.quality,
            self.max_bitrate,
            self.mp3_crc,
            self.xing,
        )

    def _command_widgets(self) -> tuple[QWidget, ...]:
        return (
            self.scheme,
            self.extension,
            self.arguments,
            self.command_bitrate,
            self.quality_row,
            self.crc,
            self.check_exit_code,
        )

    def _scheme_chosen(self) -> None:
        """Fill in the chosen encoder's extension and command line.

        As in EAC, edited options are replaced only when the user agrees.
        """
        template = template_for(str(self.scheme.currentData()))
        previous = self._settings
        edited = isinstance(
            previous, CommandSettings
        ) and self.arguments.text() not in (
            "",
            template_for(previous.scheme).arguments,
            template.arguments,
        )
        if edited:
            answer = QMessageBox.question(
                self,
                "Command-line encoder",
                "You have selected a different command line encoder!\n\n"
                "Shall I replace the additional command line parameters?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                self._remember_scheme()
                return
        self.arguments.setText(template.arguments)
        if template.extension:
            self.extension.setText(template.extension)
        self._remember_scheme()

    def _remember_scheme(self) -> None:
        # An unfinished command line is checked when the preset is saved.
        if isinstance(self._settings, CommandSettings):
            with suppress(ValueError):
                self._settings = self.value()

    def value(self) -> CodecSettings:
        if isinstance(self._settings, FlacSettings):
            return FlacSettings(compression=self.level.value())
        if isinstance(self._settings, Mp3Settings):
            return Mp3Settings(
                mode=BitrateMode(self.mode.currentData()),
                bitrate_kbps=self.bitrate.currentData(),
                vbr_quality=self.quality.value(),
                channel_mode=Mp3ChannelMode(self.channel_mode.currentData()),
                quality=self.lame_quality.currentData(),
                max_bitrate_kbps=self.max_bitrate.currentData(),
                crc=self.mp3_crc.isChecked(),
            )
        if isinstance(self._settings, OpusSettings):
            return OpusSettings(
                mode=OpusMode(self.opus_mode.currentData()),
                bitrate_kbps=self.opus_bitrate.value(),
                complexity=self.complexity.value(),
            )
        if isinstance(self._settings, CommandSettings):
            return CommandSettings(
                scheme=str(self.scheme.currentData()),
                extension=self.extension.text().strip().lstrip("."),
                arguments=self.arguments.text(),
                bitrate_kbps=self.command_bitrate.value(),
                high_quality=self.high_quality.isChecked(),
                crc=self.crc.isChecked(),
                check_exit_code=self.check_exit_code.isChecked(),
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
        # A constant bitrate has no maximum.
        self.max_bitrate.setEnabled(self.mode.currentData() != BitrateMode.CBR)
