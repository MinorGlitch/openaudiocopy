"""Native preference schema. UI labels and EAC encodings are separate concerns."""

from types import MappingProxyType

from openaudiocopy.core.models.read_command import ReadCommand, ReadMethod
from openaudiocopy.core.shortcuts import COMMANDS
from openaudiocopy.core.shortcuts import DEFAULT as DEFAULT_SHORTCUTS
from openaudiocopy.library.export_lines import DEFAULT_EXPORT_LINE
from openaudiocopy.metadata.providers import PROVIDERS

from .fields import Field

FIELDS = MappingProxyType(
    {
        "playback/device": Field(""),
        "playback/volume": Field(100, minimum=0, maximum=100),
        "playback/replay_gain": Field("off", choices=("off", "track", "album")),
        "general/setup_completed": Field(False),
        "general/show_beta_notice": Field(True),
        "general/theme": Field("native", choices=("native", "stock")),
        "general/appearance": Field("auto", choices=("auto", "light", "dark")),
        "editor/general/follow_playback": Field(True),
        "editor/general/temporary_path": Field(""),
        "extraction/fill_missing_samples": Field(True),
        # EAC's "Synchronize between tracks": a track's first read is lined up
        # with the end of the track read before it.
        "extraction/sync_track_junctions": Field(True),
        "extraction/trim_silence": Field(False),
        "extraction/skip_errors": Field(False),
        "extraction/limit_duration": Field(False),
        "extraction/duration_multiplier": Field(5, minimum=1, maximum=999),
        "extraction/cool_drive": Field(False),
        "extraction/cool_interval": Field(60, minimum=1, maximum=999),
        "extraction/cool_duration": Field(15, minimum=1, maximum=999),
        "extraction/lock_tray": Field(True),
        "extraction/recovery_quality": Field(
            "medium", choices=("low", "medium", "high", "extended")
        ),
        "general/handle_unknown_cd": Field(True),
        "general/unknown_cd_action": Field("lookup", choices=("lookup", "edit")),
        "general/display_frames": Field(False),
        "general/show_status": Field(True),
        "general/beep": Field(False),
        "general/eject": Field(False),
        # Ask before a rip replaces a file; unticked, OAC refuses to start.
        "general/ask_overwrite": Field(False),
        # EAC's "On extraction offer the possibility to": the extraction window
        # then offers to shut down, restart or hibernate when it finishes.
        "general/offer_power_action": Field(False),
        "general/power_action": Field(
            "shutdown", choices=("shutdown", "restart", "hibernate")
        ),
        "tools/create_cue": Field(False),
        "tools/cue_codes": Field(False),
        "tools/cue_cd_text": Field(True),
        "tools/cue_encoding": Field("utf-8", choices=("utf-8", "utf-8-bom", "ansi")),
        "tools/playlist": Field(False),
        "tools/playlist_extended": Field(True),
        "tools/playlist_utf8": Field(True),
        "tools/write_report": Field(True),
        "tools/report_checksum": Field(True),
        "tools/eac_log_compatibility": Field(False),
        "tools/private_report_paths": Field(True),
        # EAC's beginner mode: fewer menu commands, pages and options.
        "tools/beginner_mode": Field(False),
        "normalization/enabled": Field(False),
        "normalization/target": Field(98, minimum=0, maximum=100),
        "normalization/lower_threshold": Field(85, minimum=0, maximum=100),
        "normalization/upper_threshold": Field(99, minimum=0, maximum=100),
        "naming/folder": Field(""),
        "naming/various_folder": Field(""),
        "naming/use_various_folder": Field(False),
        "naming/image": Field("Audio image"),
        "naming/cue": Field("%albumtitle%"),
        "metadata/musicbrainz/contact": Field(""),
        "metadata/provider/offline": Field(False),
        "metadata/gnudb/email": Field(""),
        # Clear Actual CD Information: track titles become this and a number.
        "metadata/clear_base_name": Field("Track"),
        # EAC's "Lyrics search server"; OAC searches LRCLIB there.
        "metadata/lyrics/server": Field("https://lrclib.net"),
        "metadata/gd3/username": Field("", account=True),
        "metadata/gd3/password": Field("", account=True),
        "metadata/gd3/eac_subscription": Field(False),
        "metadata/ctdb/search": Field(
            "default", choices=("default", "fast", "extensive")
        ),
        # EAC's default scheme.
        "naming/scheme": Field("%tracknr2% %title%"),
        "naming/use_various_scheme": Field(False),
        "naming/various_scheme": Field("%tracknr2% - %artist% - %title%"),
        "naming/replace_spaces": Field(False),
        # Compression Options → ID3 Tag and Comment, as in EAC.
        "id3/v2": Field(True),
        "id3/version": Field("2.3", choices=("2.2", "2.3", "2.4")),
        "id3/padding_kb": Field(0, minimum=0, maximum=1024),
        "id3/text": Field("utf-16", choices=("latin-1 or utf-16", "utf-16", "utf-8")),
        "id3/v1": Field(False),
        "id3/v1_1": Field(False),
        "id3/track_total": Field(True),
        "id3/repeated": Field("separate", choices=("separate", "join")),
        "id3/unsynchronisation": Field(False),
        "id3/cover": Field(True),
        "id3/cover_to_folder": Field(False),
        "id3/cover_name": Field("folder"),
        "comment/mode": Field(
            "cd comment",
            choices=("cd comment", "track number", "crc", "freedb id", "text"),
        ),
        "comment/text": Field(""),
        # Character Replacements: EAC's table for the nine characters a
        # filename cannot hold, and three of the user's own.
        "naming/replace/quote": Field("''"),
        "naming/replace/backslash": Field("-"),
        "naming/replace/slash": Field(","),
        "naming/replace/colon": Field("-"),
        "naming/replace/question": Field(""),
        "naming/replace/asterisk": Field("x"),
        "naming/replace/less": Field("["),
        "naming/replace/greater": Field("]"),
        "naming/replace/bar": Field("!"),
        "naming/replace/custom1_character": Field(""),
        "naming/replace/custom1_text": Field(""),
        "naming/replace/custom2_character": Field(""),
        "naming/replace/custom2_text": Field(""),
        "naming/replace/custom3_character": Field(""),
        "naming/replace/custom3_text": Field(""),
        "catalog/length": Field(15, minimum=0, maximum=9999),
        "catalog/start": Field(60, minimum=0, maximum=9999),
        "catalog/fade_in": Field(2, minimum=0, maximum=9999),
        "catalog/fade_out": Field(2, minimum=0, maximum=9999),
        "directories/mode": Field("ask", choices=("ask", "specified")),
        "directories/path": Field(""),
        "write/uppercase": Field(False),
        "write/include_artist": Field(False),
        "write/disable_copy_flag": Field(True),
        # Layout → Add 2 Second Gap On Append, remembered between sessions.
        "write/append_gap": Field(False),
        # Copy CD's Write Options, remembered as EAC does.
        "write/copy_delete_image": Field(False),
        "write/copy_ask_before_writing": Field(False),
        "drive/extraction/mode": Field(
            "burst", choices=("secure", "paranoid", "fast", "burst")
        ),
        # Paranoid mode's "Disable CD-ROM drive cache".
        "drive/extraction/disable_cache": Field(False),
        "drive/extraction/accurate_stream": Field(True),
        "drive/extraction/audio_cache": Field(True),
        "drive/extraction/c2_errors": Field(False),
        "drive/read/spin_up": Field(False),
        # EAC's Drive read command, and the method Autodetect found for it.
        "drive/read/command": Field(
            ReadCommand.AUTODETECT.value,
            choices=tuple(command.value for command in ReadCommand),
        ),
        "drive/read/method": Field(
            "", choices=("", *(method.value for method in ReadMethod))
        ),
        "drive/read/big_endian": Field(False),
        "drive/read/swap_channels": Field(False),
        # EAC's CD-Text Read capable drive.
        "drive/read/cd_text": Field(True),
        # Vendor read commands D4, D5 and D8 in Autodetect and Detect Read
        # Features; on Linux they need administrator rights.
        "drive/read/vendor_commands": Field(False),
        "drive/offset/mode": Field("read", choices=("read", "combined")),
        "drive/offset/read_samples": Field(0, minimum=-999999, maximum=999999),
        "drive/offset/combined_samples": Field(0, minimum=-999999, maximum=999999),
        "drive/offset/overread": Field(False),
        # The read rate to request in kB/s; 0 selects the drive's automatic mode.
        # 0 is Automatic and -1 EAC's Current, which sends no speed command.
        "drive/offset/speed_kbps": Field(0, minimum=-1, maximum=65534),
        "drive/offset/reduce_speed": Field(True),
        "drive/offset/accuraterip": Field(True),
        "verification/online": Field(True),
        "verification/ctdb": Field(True),
        "verification/ctdb_repair": Field(True),
        # Send each eligible whole-disc rip to CTDB, as EAC's CTDB plugin does,
        # silently or after showing what would be sent.
        "verification/ctdb_submit": Field(False),
        "verification/ctdb_submit_review": Field(False),
        "drive/gaps/method": Field("auto", choices=("auto", "a", "b", "c")),
        "drive/gaps/accuracy": Field(
            "accurate", choices=("inaccurate", "accurate", "secure")
        ),
        "drive/writer/eject_mode": Field("eject", choices=("reload", "eject", "leave")),
        "drive/writer/write_codes": Field(False),
        "drive/writer/write_cd_text": Field(False),
        "encoding/keep_wave": Field(False),
        "encoding/workers": Field(1, minimum=1, maximum=4),
        "metadata/provider/name": Field(
            "musicbrainz", choices=tuple(p.identifier for p in PROVIDERS)
        ),
        "network/proxy/enabled": Field(False),
        "network/proxy/host": Field(""),
        "network/proxy/port": Field(8080, minimum=1, maximum=65535),
        "network/proxy/authentication": Field(False),
        "network/proxy/username": Field("", account=True),
        # Saved as plain text in the CFG file, by the owner's decision.
        "network/proxy/password": Field("", account=True),
        "database/export_line": Field(DEFAULT_EXPORT_LINE),
        # Print Disc Label: where it prints, on which media, the per-printer
        # alignment and the labels already used on partly used sheets.
        # "disc", or a label sheet template's key.
        "labels/target": Field("disc"),
        "labels/media": Field("hub", choices=("hub", "standard")),
        "labels/printer": Field(""),
        "labels/alignment": Field(""),
        "labels/used": Field(""),
        # The main window's size and place, and the track list's column order
        # and widths, kept between sessions.
        "window/main/geometry": Field(""),
        "window/main/columns": Field(""),
        # Each command's keys: "default", none (empty) or the user's own.
        **{command.setting_key: Field(DEFAULT_SHORTCUTS) for command in COMMANDS},
    }
)
