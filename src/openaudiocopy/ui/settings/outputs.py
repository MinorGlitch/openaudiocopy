"""Staged native output presets and user-selectable encoder executables."""

import shlex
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
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QWidget,
)

from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.core.models.encoding import (
    AlacSettings,
    CommandSettings,
    FlacSettings,
    Mp3Settings,
    OpusSettings,
    OutputPreset,
    WaveSettings,
)
from openaudiocopy.core.models.naming import NamingMetadata, NamingSettings
from openaudiocopy.core.models.output import AlbumMetadata
from openaudiocopy.core.planning.naming import album_values, folder_parts
from openaudiocopy.encoding.native_commands import as_command_preset, command_preview
from openaudiocopy.preferences import Preferences

from .codec_options import CodecOptions
from .page import SettingsPage


def check_folder_template(template: str) -> None:
    """Reject a preset folder template the planner would reject."""
    values = album_values(AlbumMetadata("Album", "Artist"), NamingMetadata(), 1)
    try:
        folder_parts(NamingSettings(folder=template), values)
    except ValueError as error:
        raise ValueError(f"Output preset folder: {error}") from error


class OutputPresetsPage(SettingsPage):
    def __init__(self, settings: Preferences) -> None:
        super().__init__(settings, "encoding")
        self._presets = list(settings.output_presets)
        self._index = -1
        if self.beginner:
            self.label(
                "Choose the output preset for compressed extraction. In beginner "
                "mode one preset is in use at a time, and it writes its files "
                "in the album folder."
            )
        else:
            self.label(
                "Choose output presets for compressed extraction. The first "
                "enabled preset writes its files beside the WAV files, in the "
                "album folder. Each additional preset writes there too, or in "
                "its own folder."
            )
        self.presets = QListWidget()
        self.presets.setMaximumHeight(140)
        self.content.addWidget(self.presets)
        actions = QHBoxLayout()
        add = QPushButton("Add preset")
        menu = QMenu(add)
        for codec, label in (
            ("wav", "WAV"),
            ("flac", "FLAC"),
            ("mp3", "MP3"),
            ("alac", "ALAC"),
            ("opus", "Opus"),
            ("command", "Command-line encoder…"),
        ):
            action = menu.addAction(label)
            action.triggered.connect(
                lambda checked=False, codec=codec: self._add(codec=codec)
            )
        add.setMenu(menu)
        self.remove = QPushButton("Remove")
        actions.addWidget(add)
        actions.addWidget(self.remove)
        actions.addStretch()
        self.content.addLayout(actions)

        self.editor = QWidget()
        form = QFormLayout(self.editor)
        self.editor_form = form
        self.name = QLineEdit()
        self.name.setMaxLength(128)
        self.enabled = QCheckBox("Use this output preset")
        self.codec = QLabel()
        self.codec_options = CodecOptions()
        self.program = QLineEdit()
        self.program.setMaxLength(4096)
        self.program.setPlaceholderText("Bundled reference FLAC encoder")
        self.browse_button = QPushButton("Browse…")
        self.bundled = QPushButton("Use bundled")
        self.test_encoder = QPushButton("Test encoder")
        self.test_encoder.setToolTip(
            "Compresses a few seconds of music with sample information and shows "
            "the command line, the encoder's output and its return code."
        )
        executable = QHBoxLayout()
        executable.addWidget(self.program, 1)
        executable.addWidget(self.browse_button)
        executable.addWidget(self.bundled)
        executable.addWidget(self.test_encoder)
        self.tags = QCheckBox("Write metadata tags")
        self.cover = QCheckBox("Embed cover artwork")
        self.deemphasis = QCheckBox("Apply de-emphasis to flagged audio")
        self.own_folder = QCheckBox("Write to its own folder:")
        self.own_folder.setToolTip(
            "Like EAC's additional filename scheme. The first enabled preset "
            "always writes in the album folder."
        )
        self.folder = QLineEdit()
        self.folder.setMaxLength(1024)
        self.folder.setPlaceholderText("Chosen output folder")
        self.folder.setToolTip(
            "Relative to the chosen output folder, with the album folder's "
            "tokens and / between folders"
        )
        folder = QHBoxLayout()
        folder.addWidget(self.own_folder)
        folder.addWidget(self.folder, 1)
        self.replay_gain = QComboBox()
        for mode, label in (
            (GainMode.OFF, "Off"),
            (GainMode.TRACK, "Scan each track"),
            (GainMode.ALBUM, "Scan selected files as one album"),
        ):
            self.replay_gain.addItem(label, mode)
        # A bundled encoder's own command line, the user's options after
        # OAC's, and its copy as a command-line encoder.
        self.extra_options = QLineEdit()
        self.extra_options.setMaxLength(1024)
        self.extra_options.setPlaceholderText("For example -e -p for FLAC")
        self.extra_options.setToolTip(
            "Your own options, added after OpenAudioCopy's. The file is still "
            "decoded and checked against the extracted audio."
        )
        self.command_line = QPlainTextEdit()
        self.command_line.setReadOnly(True)
        self.command_line.setMaximumHeight(72)
        self.command_line.setToolTip(
            "The command OpenAudioCopy runs. %source% is the extracted audio and "
            "%dest% the new file; OpenAudioCopy writes the tags and artwork "
            "and checks the file."
        )
        self.copy_command = QPushButton("Copy as command-line encoder…")
        self.copy_command.setToolTip(
            "Adds a command-line encoder with this program and these options, "
            "to edit freely. Its files are not decoded and checked."
        )
        form.addRow("Name", self.name)
        form.addRow("", self.enabled)
        form.addRow("Codec", self.codec)
        form.addRow(self.codec_options)
        form.addRow("Executable", executable)
        form.addRow("Additional options", self.extra_options)
        form.addRow("Command line", self.command_line)
        form.addRow("", self.copy_command)
        form.addRow("Folder", folder)
        form.addRow("", self.tags)
        form.addRow("", self.cover)
        form.addRow("", self.deemphasis)
        form.addRow("ReplayGain", self.replay_gain)
        # Beginner mode has no additional presets, so none has its own folder.
        self.editor_form.setRowVisible(folder, not self.beginner)
        self.content.addWidget(self.editor)
        self.content.addSpacing(12)
        # EAC's "Delete WAV after compression", switched off.
        keep_wave = self.check("keep_wave", "Keep WAV files beside the encoded files")
        keep_wave.setToolTip(
            "The WAV files stay in the album folder with the first preset's files. "
            "They have no log, CUE sheet or playlist of their own."
        )
        workers = self.number("workers", 1, 1, 4)
        self.row("Parallel encoding jobs", workers)
        self.content.addStretch()

        self.presets.currentRowChanged.connect(self._select)
        self.enabled.toggled.connect(self._use_only)
        self.enabled.toggled.connect(self._refresh_folder)
        self.own_folder.toggled.connect(self._refresh_folder)
        self.remove.clicked.connect(self._remove)
        self.browse_button.clicked.connect(self._browse)
        self.bundled.clicked.connect(self.program.clear)
        self.test_encoder.clicked.connect(self._test_encoder)
        self.codec_options.extension.textChanged.connect(self._refresh_tags)
        self.copy_command.clicked.connect(self._copy_command)
        options = self.codec_options
        for signal in (
            options.level.valueChanged,
            options.mode.currentIndexChanged,
            options.bitrate.currentIndexChanged,
            options.quality.valueChanged,
            options.channel_mode.currentIndexChanged,
            options.lame_quality.currentIndexChanged,
            options.max_bitrate.currentIndexChanged,
            options.mp3_crc.toggled,
            options.opus_mode.currentIndexChanged,
            options.opus_bitrate.valueChanged,
            options.complexity.valueChanged,
            self.extra_options.textChanged,
            self.program.textChanged,
            self.tags.toggled,
        ):
            signal.connect(self._show_command)
        self._refresh()

    def _save_current(self) -> None:
        if 0 <= self._index < len(self._presets):
            if not self.name.text().strip():
                raise ValueError("Output preset needs a name")

            preset = self._presets[self._index]
            folder = None
            if self.own_folder.isChecked():
                folder = self.folder.text().strip()
                check_folder_template(folder)
            self._presets[self._index] = replace(
                preset,
                name=self.name.text(),
                enabled=self.enabled.isChecked(),
                executable=self.program.text(),
                settings=self.codec_options.value(),
                write_tags=self.tags.isChecked(),
                embed_cover=self.cover.isChecked(),
                replay_gain=GainMode(self.replay_gain.currentData()),
                deemphasis=self.deemphasis.isChecked(),
                folder=folder,
                extra_options=self.extra_options.text().strip(),
            )
            item = self.presets.item(self._index)
            if item is not None:
                item.setText(self._presets[self._index].name)

    def _save_before_switch(self) -> bool:
        try:
            self._save_current()
        except ValueError as error:
            # currentRowChanged runs after Qt has moved the selection. Restore it
            # before showing the error, keeping the user's draft in the editor.
            blocked = self.presets.blockSignals(True)
            self.presets.setCurrentRow(self._index)
            self.presets.blockSignals(blocked)
            QMessageBox.warning(self, "Invalid output preset", str(error))
            return False

        return True

    def output_presets(self) -> tuple[OutputPreset, ...]:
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
        if not self._save_before_switch():
            return

        self._index = index
        if index < 0:
            return
        preset = self._presets[index]
        wave = isinstance(preset.settings, WaveSettings)
        command = isinstance(preset.settings, CommandSettings)
        self.name.setText(preset.name)
        self.enabled.setChecked(preset.enabled)
        self.codec.setText(
            {
                "wav": "WAV",
                "flac": "FLAC",
                "mp3": "MP3 (LAME)",
                "alac": "ALAC (M4A)",
                "opus": "Opus",
                "command": "Command-line encoder",
            }[preset.codec]
        )
        self.codec_options.load(preset.settings)
        self.program.setText(preset.executable)
        self.program.setPlaceholderText(
            {
                "wav": "Built-in WAV writer",
                "flac": "Bundled reference FLAC encoder",
                "mp3": "Bundled LAME encoder",
                "alac": "Bundled refalac encoder",
                "opus": "Bundled opusenc encoder",
                "command": "The encoder program, with its full path",
            }[preset.codec]
        )
        for widget in (
            self.program,
            self.browse_button,
            self.bundled,
            self.tags,
            self.cover,
            self.replay_gain,
        ):
            widget.setEnabled(not wave)
        # A command-line encoder gets its tags and cover through the command
        # line, and nothing reads its files back for ReplayGain.
        for widget in (self.bundled, self.replay_gain):
            widget.setEnabled(not wave and not command)
        self._refresh_tags()
        self.test_encoder.setVisible(command)
        bundled = not wave and not command
        self.extra_options.setText(preset.extra_options)
        for widget in (self.extra_options, self.command_line, self.copy_command):
            self.editor_form.setRowVisible(widget, bundled)
        self.cover.setText(
            "Pass the cover image (%hascover%, %coverfile%)"
            if command
            else "Embed cover artwork"
        )
        # For a command-line encoder this is EAC's "Add ID3 tag": tags come
        # through the command line, and an MP3 file can also get an ID3 tag.
        self.tags.setText("Add ID3 tag" if command else "Write metadata tags")
        self.tags.setToolTip(
            "Writes an ID3 tag, as set on the ID3 Tag page, before the encoder's "
            "MP3 file. Other tags come through the command line's placeholders."
            if command
            else ""
        )
        self.tags.setChecked(preset.write_tags)
        self.replay_gain.setCurrentIndex(self.replay_gain.findData(preset.replay_gain))
        self.cover.setChecked(preset.embed_cover)
        self.deemphasis.setChecked(preset.deemphasis)
        self.own_folder.setChecked(preset.folder is not None)
        self.folder.setText(preset.folder or "")
        self._refresh_folder()
        self._show_command()

    def _use_only(self, enabled: bool) -> None:
        """In beginner mode, using one preset stops using the others."""
        if not self.beginner or not enabled:
            return

        self._presets = [
            preset if index == self._index else replace(preset, enabled=False)
            for index, preset in enumerate(self._presets)
        ]

    def _primary(self) -> bool:
        """Whether the edited preset is the first enabled one, as now staged."""
        for index, preset in enumerate(self._presets):
            enabled = preset.enabled
            if index == self._index:
                enabled = self.enabled.isChecked()
            if enabled:
                return index == self._index
        return False

    def _refresh_folder(self) -> None:
        # The first enabled preset writes beside the WAV files; its folder
        # template is kept but not used.
        primary = self._primary()
        self.own_folder.setEnabled(not primary)
        self.folder.setEnabled(not primary and self.own_folder.isChecked())

    def _add(self, *, codec: str = "flac") -> None:
        if len(self._presets) >= 16:
            return
        if not self._save_before_switch():
            return

        self._presets.append(
            OutputPreset(
                identifier=codec + "-" + uuid4().hex[:8],
                name={
                    "opus": "Opus output",
                    "command": "Command-line encoder",
                }.get(codec, codec.upper() + " output"),
                settings={
                    "wav": WaveSettings,
                    "flac": FlacSettings,
                    "mp3": Mp3Settings,
                    "alac": AlacSettings,
                    "opus": OpusSettings,
                    "command": CommandSettings,
                }[codec](),
                write_tags=codec not in ("wav", "command"),
                embed_cover=codec != "wav",
            )
        )
        self._index = len(self._presets) - 1
        self._use_only(self._presets[self._index].enabled)
        self._refresh(self._index)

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

    def _test_encoder(self) -> None:
        from .encoder_test import EncoderTestDialog

        if not self._save_before_switch():
            return
        preset = self._presets[self._index]
        dialog = EncoderTestDialog(preset, self)
        if dialog.exec() and dialog.chosen_bitrate is not None:
            self.codec_options.command_bitrate.setValue(dialog.chosen_bitrate)

    def _show_command(self) -> None:
        try:
            draft = replace(
                self._presets[self._index],
                executable=self.program.text(),
                settings=self.codec_options.value(),
                write_tags=self.tags.isChecked(),
                extra_options=self.extra_options.text().strip(),
            )
        except (ValueError, IndexError) as error:
            self.command_line.setPlainText(str(error))
            return
        arguments = command_preview(draft)
        self.command_line.setPlainText(
            "" if arguments is None else shlex.join(arguments)
        )

    def _copy_command(self) -> None:
        if not self._save_before_switch() or len(self._presets) >= 16:
            return
        self._presets.append(as_command_preset(self._presets[self._index]))
        self._index = len(self._presets) - 1
        self._use_only(self._presets[self._index].enabled)
        self._refresh(self._index)

    def _refresh_tags(self) -> None:
        """A command-line encoder can add an ID3 tag to MP3 files only."""
        if not 0 <= self._index < len(self._presets):
            return
        settings = self._presets[self._index].settings
        if isinstance(settings, WaveSettings):
            enabled = False
        elif isinstance(settings, CommandSettings):
            extension = self.codec_options.extension.text().strip().lstrip(".")
            enabled = extension.lower() == "mp3"
        else:
            enabled = True
        self.tags.setEnabled(enabled)
        if not enabled:
            self.tags.setChecked(False)
