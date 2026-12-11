"""Translate verified EAC preferences into the application's semantic settings."""

from collections.abc import Callable

from openaudiocopy.importing.model import ImportNote, NoteKind
from openaudiocopy.library.export_lines import validate_export_line
from openaudiocopy.preferences.fields import SettingValue
from openaudiocopy.preferences.model import SettingsSnapshot
from openaudiocopy.preferences.network import proxy_server
from openaudiocopy.preferences.schema import FIELDS

from .naming import split_naming_scheme
from .profile_reader import WireField

NAMING_FIELDS = {
    "FileNamingConvention": ("naming/scheme", "naming/folder"),
    "VariousFileNamingConvention": ("naming/various_scheme", "naming/various_folder"),
}

# Each association is intentional. Unmapped EAC fields are reviewed separately.
DIRECT = {
    "Normalize": "normalization/enabled",
    "FillUpMissingSamples": "extraction/fill_missing_samples",
    "SyncTrackJunctions": "extraction/sync_track_junctions",
    "RemoveSilence": "extraction/trim_silence",
    "SkipOnError": "extraction/skip_errors",
    "SkipAfterTime": "extraction/limit_duration",
    "SkipTimeLimit": "extraction/duration_multiplier",
    "CoolDown": "extraction/cool_drive",
    "CoolDownAfterMinutes": "extraction/cool_interval",
    "CoolDownLength": "extraction/cool_duration",
    "LockDrive": "extraction/lock_tray",
    "TimeDisplayUsingFrames": "general/display_frames",
    "ShowExtractionStatus": "general/show_status",
    "BeepWhenDone": "general/beep",
    "EjectWhenDone": "general/eject",
    "AskOverwrite": "general/ask_overwrite",
    "EasyGUI": "tools/beginner_mode",
    # Compression Options → ID3 Tag and Comment.
    "UseID3V2": "id3/v2",
    "ID3V2Padding": "id3/padding_kb",
    "WriteV1Tags": "id3/v1",
    "UseID3V11": "id3/v1_1",
    "DoID3Unsync": "id3/unsynchronisation",
    "AddCoverToID3V2": "id3/cover",
    "WriteCoverToFolder": "id3/cover_to_folder",
    "CoverFolder": "id3/cover_name",
    "ID3CommentFieldText": "comment/text",
    "DetectUPC": "tools/cue_codes",
    "AddCDTextToCUESheet": "tools/cue_cd_text",
    "WriteM3U": "tools/playlist",
    "WriteExtendedM3U": "tools/playlist_extended",
    "WriteUTF8M3U": "tools/playlist_utf8",
    "AutoSaveStatus": "tools/write_report",
    "AddChecksumLogFile": "tools/report_checksum",
    "NumEncodingThreads": "encoding/workers",
    "UseVariousFileNamingConvention": "naming/use_various_scheme",
    "FileNameReplaceSpaces": "naming/replace_spaces",
    "CatalogLength": "catalog/length",
    "CatalogStartPos": "catalog/start",
    "CatalogFadeInLength": "catalog/fade_in",
    "CatalogFadeLength": "catalog/fade_out",
    "DirectorySpecification": "directories/path",
    "CDTextUpper": "write/uppercase",
    "CDTextIncludeArtist": "write/include_artist",
    "DisableCopyProtection": "write/disable_copy_flag",
    "ScrollWave": "editor/general/follow_playback",
    "TempPath": "editor/general/temporary_path",
}


class Mapping:
    def __init__(self, fields: tuple[WireField, ...]) -> None:
        self.fields: dict[str, WireField] = {}
        self.notes: list[ImportNote] = []
        self.values: dict[str, SettingValue] = {}
        self.used: set[str] = set()

        for value in fields:
            previous = self.fields.get(value.name)

            if (
                previous
                and previous.data != value.data
                and (value.name in DIRECT or value.name in NAMING_FIELDS)
            ):
                self.notes.append(
                    ImportNote(
                        value.name,
                        "Repeated values differ; the last value wins.",
                        kind=NoteKind.CHANGED,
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

        # Without UTF-16, EAC writes Latin-1 and loses other characters;
        # OpenAudioCopy writes those fields as UTF-16 instead.
        self.convert(
            "WriteID3UTF16",
            "id3/text",
            lambda f: "utf-16" if f.integer() else "latin-1 or utf-16",
        )

        enums = {
            "NumberReads": (
                "extraction/recovery_quality",
                {1: "low", 3: "medium", 5: "high"},
            ),
            # EAC's DirectoryUse is 1 for "Ask every time", 0 for "Use this
            # directory".
            "DirectoryUse": ("directories/mode", {1: "ask", 0: "specified"}),
            # EAC deletes the WAV after compression when this is 1.
            "ExternalEncoderDeleteSource": ("encoding/keep_wave", {1: False, 0: True}),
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
                        kind=NoteKind.CHANGED,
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

        self._email()
        self._provider()
        self._naming()
        self._proxy()
        self._export_line()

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

    def _proxy(self) -> None:
        """EAC's Internet Options proxy fields; its credential blocks stay out.

        EAC keeps the proxy user name and password in the registry and does
        not load them from a profile, so OAC does not import them.
        """
        for source, key in (
            ("UseProxy", "network/proxy/enabled"),
            ("UseProxyAuthentification", "network/proxy/authentication"),
        ):
            self.convert(source, key, lambda f: f.integer() != 0)

        self.convert("ProxyServer", "network/proxy/host", lambda f: f.string())

        port = self.integer("ProxyPort")
        # A fresh EAC profile holds port 0, meaning that none was entered.
        if port is not None and port != 0:
            self.assign("network/proxy/port", port, "ProxyPort")

        if not self.values.get("network/proxy/enabled"):
            return

        server_only = self.values | {"network/proxy/authentication": False}
        try:
            proxy_server(SettingsSnapshot(server_only))
        except ValueError as error:
            self.values["network/proxy/enabled"] = False
            self.notes.append(
                ImportNote("UseProxy", f"The proxy is left off: {error}.")
            )
            return

        if self.values.get("network/proxy/authentication"):
            self.notes.append(
                ImportNote(
                    "UseProxyAuthentification",
                    "Enter the proxy username and password in "
                    "Database Options → Proxy.",
                )
            )

    def _export_line(self) -> None:
        source = "DatabaseExportLine"
        if source not in self.fields:
            return

        self.used.add(source)

        try:
            line = self.fields[source].string()
        except UnicodeError:
            self.notes.append(ImportNote(source, "Malformed text; left unchanged."))
            return

        # EAC replaces an empty line with its default when it starts.
        if not line:
            return

        try:
            validate_export_line(line)
        except ValueError as error:
            self.notes.append(ImportNote(source, f"{error}; left unchanged."))
            return

        self.assign("database/export_line", line, source)

    def _email(self) -> None:
        if not {"EMailUserName", "EMailHostName"} <= self.fields.keys():
            return

        self.used.update(("EMailUserName", "EMailHostName"))

        try:
            user = self.fields["EMailUserName"].string()
            host = self.fields["EMailHostName"].string()
            self.assign(
                "metadata/gnudb/email", user + ("@" + host if host else ""), "Email"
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
