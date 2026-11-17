"""Native preference schema. UI labels and EAC encodings are separate concerns."""

from types import MappingProxyType

from openaudiocopy.metadata.providers import PROVIDERS

from .fields import Field

FIELDS = MappingProxyType(
    {
        "playback/device": Field(""),
        "playback/volume": Field(100, minimum=0, maximum=100),
        "playback/replay_gain": Field("off", choices=("off", "track", "album")),
        "general/setup_completed": Field(False),
        "general/theme": Field("native", choices=("native", "stock")),
        "general/appearance": Field("auto", choices=("auto", "light", "dark")),
        "editor/general/follow_playback": Field(True),
        "editor/general/temporary_path": Field(""),
        "extraction/fill_missing_samples": Field(True),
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
        "tools/create_cue": Field(False),
        "tools/cue_codes": Field(False),
        "tools/cue_cd_text": Field(True),
        "tools/playlist": Field(False),
        "tools/playlist_extended": Field(True),
        "tools/playlist_utf8": Field(True),
        "tools/write_report": Field(True),
        "tools/report_checksum": Field(True),
        "tools/eac_log_compatibility": Field(False),
        "tools/private_report_paths": Field(True),
        "normalization/enabled": Field(False),
        "normalization/target": Field(98, minimum=0, maximum=100),
        "normalization/lower_threshold": Field(85, minimum=0, maximum=100),
        "normalization/upper_threshold": Field(99, minimum=0, maximum=100),
        "naming/folder": Field(""),
        "naming/various_folder": Field(""),
        "naming/use_various_folder": Field(False),
        "naming/image": Field("Audio image"),
        "naming/cue": Field("Tracks"),
        "metadata/musicbrainz/contact": Field(""),
        "metadata/provider/offline": Field(False),
        "metadata/gnudb/email": Field(""),
        "metadata/gd3/eac_subscription": Field(False),
        "metadata/ctdb/search": Field(
            "default", choices=("default", "fast", "extensive")
        ),
        "naming/scheme": Field("%tracknr2% - %title%"),
        "naming/use_various_scheme": Field(False),
        "naming/various_scheme": Field("%tracknr2% - %artist% - %title%"),
        "naming/replace_spaces": Field(False),
        "catalog/length": Field(15, minimum=0, maximum=9999),
        "catalog/start": Field(60, minimum=0, maximum=9999),
        "catalog/fade_in": Field(2, minimum=0, maximum=9999),
        "catalog/fade_out": Field(2, minimum=0, maximum=9999),
        "directories/mode": Field("ask", choices=("ask", "specified")),
        "directories/path": Field(""),
        "write/uppercase": Field(False),
        "write/include_artist": Field(False),
        "write/disable_copy_flag": Field(True),
        "drive/extraction/mode": Field("burst", choices=("secure", "burst")),
        "drive/extraction/accurate_stream": Field(True),
        "drive/extraction/audio_cache": Field(True),
        "drive/extraction/c2_errors": Field(False),
        "drive/read/spin_up": Field(False),
        "drive/offset/mode": Field("read", choices=("read", "combined")),
        "drive/offset/read_samples": Field(0, minimum=-999999, maximum=999999),
        "drive/offset/combined_samples": Field(0, minimum=-999999, maximum=999999),
        "drive/offset/overread": Field(False),
        "drive/offset/speed": Field(
            "actual",
            choices=("actual", "1x", "2x", "4x", "8x", "16x", "24x", "32x", "48x"),
        ),
        "drive/offset/reduce_speed": Field(True),
        "drive/offset/accuraterip": Field(True),
        "verification/online": Field(True),
        "verification/ctdb": Field(True),
        "verification/ctdb_repair": Field(True),
        "drive/gaps/method": Field("auto", choices=("auto", "a", "b", "c")),
        "drive/gaps/accuracy": Field(
            "accurate", choices=("inaccurate", "accurate", "secure")
        ),
        "drive/writer/offset": Field(0, minimum=-999999, maximum=999999),
        "drive/writer/eject_mode": Field("eject", choices=("reload", "eject", "leave")),
        "drive/writer/write_codes": Field(False),
        "drive/writer/write_cd_text": Field(False),
        "encoding/keep_wave": Field(False),
        "encoding/workers": Field(1, minimum=1, maximum=4),
        "metadata/provider/name": Field(
            "musicbrainz", choices=tuple(p.identifier for p in PROVIDERS)
        ),
    }
)
