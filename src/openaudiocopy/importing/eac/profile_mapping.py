"""Translate verified EAC preferences into the application's semantic settings."""

from collections.abc import Callable

from openaudiocopy.importing.model import ImportNote
from openaudiocopy.preferences.fields import SettingValue
from openaudiocopy.preferences.model import SettingsSnapshot
from openaudiocopy.preferences.schema import FIELDS

from .naming import split_naming_scheme
from .profile_reader import WireField

NAMING_FIELDS = {
    "FileNamingConvention": ("naming/scheme", "naming/folder"),
    "VariousFileNamingConvention": ("naming/various_scheme", "naming/various_folder"),
}

# Each association is intentional. Unmapped legacy fields are reviewed separately.
DIRECT = {
    "Normalize": "normalization/enabled",
    "FillUpMissingSamples": "extraction/fill_missing_samples",
    "SyncTrackJunctions": "extraction/synchronize_tracks",
    "RemoveSilence": "extraction/trim_silence",
    "SkipOnError": "extraction/skip_errors",
    "SkipAfterTime": "extraction/limit_duration",
    "SkipTimeLimit": "extraction/duration_multiplier",
    "CoolDown": "extraction/cool_drive",
    "CoolDownAfterMinutes": "extraction/cool_interval",
    "CoolDownLength": "extraction/cool_duration",
    "LockDrive": "extraction/lock_tray",
    "UseRawCDPlayMethod": "general/alternate_playback",
    "TimeDisplayUsingFrames": "general/display_frames",
    "AskOverwrite": "general/confirm_overwrite",
    "ShowExtractionStatus": "general/show_status",
    "BeepWhenDone": "general/beep",
    "EjectWhenDone": "general/eject",
    "WaitForExternalCompressors": "general/wait_for_compressors",
    "CreateEnglishLogFile": "general/english_logs",
    "DetectUPC": "tools/cue_codes",
    "AddCDTextToCUESheet": "tools/cue_cd_text",
    "WriteM3U": "tools/playlist",
    "WriteExtendedM3U": "tools/playlist_extended",
    "WriteUTF8M3U": "tools/playlist_utf8",
    "AutoSaveStatus": "tools/write_report",
    "AddChecksumLogFile": "tools/report_checksum",
    "ConvertBMPToJPG": "tools/convert_cover",
    "BackgroundExternalCompression": "tools/queue_compressors",
    "NumEncodingThreads": "tools/compressor_threads",
    "NoCompressionWindow": "tools/hide_compressor_window",
    "AskForSubmission": "tools/offer_drive_submission",
    "EasyGUI": "tools/beginner_mode",
    "UseVariousFileNamingConvention": "naming/use_various_scheme",
    "FileNameReplaceSpaces": "naming/replace_spaces",
    "FileNamingConvention2nd": "naming/additional/scheme",
    "VariousFileNamingConvention2nd": "naming/additional/various_scheme",
    "UseVariousFileNamingConvention2nd": "naming/additional/use_various_scheme",
    "FileNameReplaceSpaces2nd": "naming/additional/replace_spaces",
    "CatalogLength": "catalog/length",
    "CatalogStartPos": "catalog/start",
    "CatalogFadeInLength": "catalog/fade_in",
    "CatalogFadeLength": "catalog/fade_out",
    "DirectorySpecification": "directories/path",
    "CDTextUpper": "write/uppercase",
    "CDTextIncludeArtist": "write/include_artist",
    "DisableCopyProtection": "write/disable_copy_flag",
    "UseCDRDAO": "write/cdrdao",
    "ScrollWave": "editor/general/follow_playback",
    "CreateProfile": "editor/general/waveform_profile",
    "DoubleChannelOnPlayback": "editor/general/double_mono",
    "EnableUndo": "editor/general/undo_enabled",
    "UndoPath": "editor/general/undo_path",
    "TempPath": "editor/general/temporary_path",
    "CompareMoreExact": "editor/compare/exact",
    "DisplayNoLevelMeter": "editor/record/disable_meter",
    "FreeMemoryBeforeLoopRecording": "editor/record/free_memory",
    "InternalFileExtension": "waveform/extension",
    "InternalAddNoHeader": "waveform/headerless",
    "UseLAMEDecoder": "tags/comment/lame_decoder",
    "ID3CommentFieldText": "tags/comment/text",
    "WriteV1Tags": "tags/v1",
    "UseID3V2": "tags/v2",
    "ID3V2Padding": "tags/padding_kb",
    "UseID3V11": "tags/v11",
    "V2.4.0": "tags/v24",
    "UseTracknumberTotal": "tags/track_total",
    "DoID3Unsync": "tags/unsynchronization",
    "WriteID3UTF16": "tags/utf16",
    "AddCoverToID3V2": "tags/embed_cover",
    "WriteCoverToFolder": "tags/cover_file",
    "CoverFolder": "tags/cover_name",
    "UseProxy": "metadata/online/proxy",
    "ProxyServer": "metadata/online/proxy_server",
    "ProxyPort": "metadata/online/proxy_port",
    "UseProxyAuthentification": "metadata/online/proxy_auth",
    "UseLocalCDDB": "metadata/local/enabled",
    "LocalCDDBPath": "metadata/local/path",
    "DatabaseExportLine": "metadata/export/scheme",
}


class Mapping:
    def __init__(self, fields: tuple[WireField, ...]) -> None:
        self.fields: dict[str, WireField] = {}
        self.notes: list[ImportNote] = []
        self.values: dict[str, SettingValue] = {}
        self.used: set[str] = set()
        self.replacements = [
            value for value in fields if value.name == "CharacterReplacements"
        ]

        for value in fields:
            previous = self.fields.get(value.name)

            if (
                previous
                and previous.data != value.data
                and (value.name in DIRECT or value.name in NAMING_FIELDS)
            ):
                self.notes.append(
                    ImportNote(
                        value.name, "Repeated values differ; the last value wins."
                    )
                )

            self.fields[value.name] = value

    def assign(self, key: str, value: SettingValue, source: str) -> None:
        try:
            self.values[key] = FIELDS[key].validate(key, value)
        except ValueError:
            self.notes.append(
                ImportNote(
                    source, "Value is outside the supported native setting range."
                )
            )

    def convert(
        self, source: str, key: str, read: Callable[[WireField], SettingValue]
    ) -> None:
        if source not in self.fields:
            return

        self.used.add(source)

        try:
            value = read(self.fields[source])
        except ValueError, KeyError, IndexError, UnicodeError:
            self.notes.append(
                ImportNote(source, "Unsupported or malformed value; left unchanged.")
            )
        else:
            self.assign(key, value, source)

    def integer(self, source: str) -> int | None:
        if source not in self.fields:
            return None

        self.used.add(source)
        return self.fields[source].integer()

    def finish(self) -> SettingsSnapshot:
        for source, key in DIRECT.items():
            default = FIELDS[key].default

            if isinstance(default, str):
                self.convert(source, key, lambda f: f.string())
            elif isinstance(default, bool):
                self.convert(source, key, lambda f: f.integer() != 0)
            else:
                self.convert(source, key, lambda f: f.integer())

        enums = {
            "NumberReads": (
                "extraction/recovery_quality",
                {1: "low", 3: "medium", 5: "high"},
            ),
            "ExtractionPriority": (
                "extraction/priority",
                {0: "idle", 1: "normal", 2: "high"},
            ),
            "DirectoryUse": ("directories/mode", {0: "ask", 1: "specified"}),
            "UseWindowsLocalCDDBFormat": (
                "metadata/local/format",
                {0: "unix", 1: "windows", -1: "windows"},
            ),
            "UseMemoryProcessing": (
                "editor/general/temporary_storage",
                {0: "disk", 1: "memory", -1: "memory"},
            ),
            "ID3CommentFieldType": (
                "tags/comment/mode",
                {
                    0: "track_number",
                    1: "crc",
                    2: "custom",
                    3: "cddb_id",
                    4: "album_comment",
                },
            ),
        }

        for source, (key, options) in enums.items():
            self.convert(source, key, lambda f, options=options: options[f.integer()])

        for source, key in (
            ("NormalizeToLevel", "target"),
            ("NormalizeLowerBound", "lower_threshold"),
            ("NormalizeUpperBound", "upper_threshold"),
        ):
            self.convert(
                source,
                "normalization/" + key,
                lambda f: (f.integer() + 1) * 100 // 32767,
            )

            if source in self.fields:
                self.notes.append(
                    ImportNote(
                        source,
                        "Converted to the displayed whole percentage; "
                        "raw amplitude is discarded.",
                    )
                )

        query = self.integer("RetrieveCDDBOnUnknownCD")
        edit = self.integer("OpenCDInfoDialog")

        if query is not None and edit is not None:
            self.assign(
                "general/handle_unknown_cd", bool(query or edit), "Unknown CD handling"
            )
            self.assign(
                "general/unknown_cd_action",
                "edit" if edit else "lookup",
                "Unknown CD handling",
            )

        reset = self.integer("ResetOnly")
        hibernate = self.integer("HibernateOnly")

        if reset is not None and hibernate is not None:
            if hibernate:
                power_action = "hibernate"
            elif reset:
                power_action = "restart"
            else:
                power_action = "shutdown"

            self.assign("general/power_action", power_action, "Power action")

        self._email()
        self._provider()
        self._replacements()
        self._naming()

        return SettingsSnapshot(self.values)

    def _naming(self) -> None:
        for source, (filename_key, folder_key) in NAMING_FIELDS.items():
            if source not in self.fields:
                continue
            self.used.add(source)
            try:
                folder, filename = split_naming_scheme(self.fields[source].string())
            except ValueError as error:
                self.notes.append(ImportNote(source, f"Naming scheme omitted: {error}"))
                continue
            self.assign(filename_key, filename, source)
            self.assign(folder_key, folder, source)
            if folder_key == "naming/various_folder":
                self.assign("naming/use_various_folder", True, source)

    def _replacements(self) -> None:
        if not self.replacements:
            return

        self.used.add("CharacterReplacements")
        fixed = (
            "quote",
            "backslash",
            "slash",
            "colon",
            "asterisk",
            "question",
            "less",
            "greater",
            "pipe",
        )

        for index, field in enumerate(self.replacements):
            try:
                # Each row is a UTF-16 key followed by its replacement string.
                value = WireField(field.name, field.data[2:], True).string()

                if index < len(fixed):
                    self.assign("replacements/" + fixed[index], value, field.name)
                else:
                    key = field.data[:2].decode("utf-16-le").rstrip("\0")
                    prefix = f"replacements/custom_{index - 8}_"
                    self.assign(prefix + "source", key, field.name)
                    self.assign(prefix + "replacement", value, field.name)
            except UnicodeError:
                self.notes.append(
                    ImportNote(field.name, "Malformed character replacement omitted.")
                )

    def _email(self) -> None:
        if not {"EMailUserName", "EMailHostName"} <= self.fields.keys():
            return

        self.used.update(("EMailUserName", "EMailHostName"))

        try:
            user = self.fields["EMailUserName"].string()
            host = self.fields["EMailHostName"].string()
            self.assign(
                "metadata/online/email", user + ("@" + host if host else ""), "Email"
            )
        except UnicodeError:
            self.notes.append(ImportNote("Email", "Malformed text; left unchanged."))

    def _provider(self) -> None:
        source = "MetadataProviderName"
        if source not in self.fields:
            return

        self.used.add(source)
        aliases = {
            "accuraterip": "accuraterip",
            "accuraterip meta": "accuraterip",
            "cuetools db metadata plugin": "ctdb",
            "freedb": "freedb",
            "gd3": "gd3",
            "gd3 metadata plugin": "gd3",
        }

        self.convert(
            source, "metadata/provider/name", lambda f: aliases[f.string().casefold()]
        )
