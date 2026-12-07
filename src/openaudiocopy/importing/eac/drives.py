"""Decode saved drive preferences without attaching them to local hardware."""

from openaudiocopy.core.models.read_command import EAC_COMMAND_ORDER
from openaudiocopy.importing.model import DriveCandidate, ImportNote, NoteKind
from openaudiocopy.preferences.fields import SettingValue
from openaudiocopy.preferences.model import SettingsSnapshot
from openaudiocopy.preferences.schema import FIELDS

from .profile_reader import Cursor, WireField

# Wire locations are adapter details, not native model fields.
_PACKED = {
    "gap": (31, 2),
    "read_offset": (20, 4),
    "speed": (16, 4),
    "disable_cache": (24, 1),
    "cd_text": (10, 2),
    "mode": (25, 2),
    "command": (37, 2),
    "reduce_speed_inverse": (27, 2),
    "big_endian": (29, 2),
    "swap_channels": (33, 2),
    "spin_up": (35, 2),
    "overread": (39, 2),
    "secure_features": (12, 2),
}
_EXTRAS = {
    "write_offset": (0, 4),
    "write_eject": (16, 4),
    "write_options": (20, 4),
    "combined_offset": (24, 4),
    "use_combined": (28, 4),
    "accuraterip": (36, 2),
}
_TYPED = (
    ("accuracy", 4),
    ("method", 4),
    ("read_offset", 4),
    ("combined_offset", 4),
    ("use_combined", 1),
    ("c2_correction", 1),
    ("speed", 4),
    ("disable_cache", 1),
    ("cd_text", 2),
    ("no_bcd", 2),
    ("mode", 2),
    ("command", 2),
    ("reduce_speed", 1),
    ("big_endian", 1),
    ("swap_channels", 1),
    ("spin_up", 1),
    ("overread", 1),
    ("secure_features", 2),
    ("write_offset", 4),
    ("write_eject", 4),
    ("write_speed", 4),
    ("write_mode", 4),
    ("write_options", 4),
    ("close_method", 4),
)


def _map(
    values: dict[str, int], name: str, notes: list[ImportNote]
) -> SettingsSnapshot:
    result: dict[str, SettingValue] = {}

    def put(key: str, value: SettingValue) -> None:
        key = "drive/" + key
        try:
            result[key] = FIELDS[key].validate(key, value)
        except ValueError:
            notes.append(ImportNote(name, f"Unsupported {key}; left unchanged."))

    for source, key in {
        "read_offset": "offset/read_samples",
        "combined_offset": "offset/combined_samples",
    }.items():
        put(key, values[source])

    # A writer offset is saved for one identified drive and firmware, which a
    # saved EAC drive record does not establish. It is reported, not applied.
    if values["write_offset"]:
        notes.append(
            ImportNote(
                name,
                f"Write samples offset {values['write_offset']:+d} was not "
                "imported: writer offsets are saved per drive and firmware. "
                "Measure it with an offset test CD, or enter it in that "
                "drive's Writer options.",
            )
        )

    for source, key in {
        "reduce_speed": "offset/reduce_speed",
        "spin_up": "read/spin_up",
        "overread": "offset/overread",
        "accuraterip": "offset/accuraterip",
        # Paranoid mode's "Disable CD-ROM drive cache".
        "disable_cache": "extraction/disable_cache",
    }.items():
        put(key, values[source] != 0)

    put("offset/mode", "combined" if values["use_combined"] else "read")
    mode = values["mode"]

    if 0 <= mode <= 7:
        put(
            "extraction/mode",
            {0: "burst", 1: "fast", 2: "paranoid"}.get(mode, "secure"),
        )
        features = mode - 2 if mode >= 3 else values["secure_features"]

        if features in (0, 1, 2, 3, 4, 5):
            put("extraction/accurate_stream", features != 2)
            put("extraction/audio_cache", features in (0, 2, 3, 5))
            put("extraction/c2_errors", features in (4, 5))
        else:
            notes.append(
                ImportNote(name, "Unsupported secure-read feature combination.")
            )
    else:
        notes.append(ImportNote(name, "Unsupported extraction mode; left unchanged."))

    for source, key, choices in (
        ("method", "gaps/method", ("a", "b", "c")),
        ("accuracy", "gaps/accuracy", ("inaccurate", "accurate", "secure")),
    ):
        value = values[source]

        if 0 <= value < len(choices):
            put(key, choices[value])
        else:
            notes.append(ImportNote(name, f"Unsupported {key}; left unchanged."))

    # Speed and command codes require device-specific resolution, not combo indexes.
    if values["speed"] == -1:
        put("offset/speed_kbps", 0)
    else:
        notes.append(
            ImportNote(
                name,
                "Saved read speed needs selection for the destination drive.",
                kind=NoteKind.REVIEW,
            )
        )

    # EAC saves the Drive read command as its place in EAC's list.
    command = values["command"]
    if 0 <= command < len(EAC_COMMAND_ORDER):
        put("read/command", EAC_COMMAND_ORDER[command].value)
    else:
        notes.append(ImportNote(name, "Unsupported read command; left unchanged."))
    put("read/big_endian", values["big_endian"] != 0)
    put("read/swap_channels", values["swap_channels"] != 0)
    # EAC starts with CD-Text Read capable cleared and most users never tick
    # it, so only a ticked box is a choice worth bringing over.
    if values["cd_text"] != 0:
        put("read/cd_text", True)

    notes.append(
        ImportNote(
            name,
            "Cache handling is set by the native drive adapter; writer "
            "capabilities need destination-drive setup.",
        )
    )
    return SettingsSnapshot(result)


def _names(data: bytes) -> tuple[str, ...]:
    return tuple(
        data[i : i + 64].split(b"\0", 1)[0].decode("ascii", errors="replace")
        for i in range(0, 2048, 64)
    )


def read_drives(
    fields: tuple[WireField, ...], notes: list[ImportNote]
) -> tuple[DriveCandidate, ...]:
    lookup = {value.name: value for value in fields}
    result = []

    if "TypedDriveNames" in lookup:
        names = tuple(name for name in _names(lookup["TypedDriveNames"].data) if name)
        records = [value for value in fields if value.name == "TypedDriveSettings"]
        ar = [value for value in fields if value.name == "TypedDriveAccurateRip"]

        for index, record in enumerate(records):
            cursor = Cursor(record.data)
            values = {
                name: int.from_bytes(cursor.take(size), "little", signed=True)
                for name, size in _TYPED
            }
            values["accuraterip"] = ar[index].data[0]
            name = f"Drive record {index + 1}"
            result.append(DriveCandidate(name, _map(values, name, notes), names))

        if records:
            notes.append(
                ImportNote(
                    "Drive association",
                    "Drive-only files do not identify "
                    "which name belongs to each record. "
                    "Choose the source name explicitly or use a complete EAC profile.",
                    kind=NoteKind.REVIEW,
                )
            )
    elif "SavedDriveRecords" in lookup:
        count = lookup["SavedDriveCount"].integer()
        names = _names(lookup["SavedDriveNames"].data)

        for index in range(count):
            record = lookup["SavedDriveRecords"].data[index * 41 : (index + 1) * 41]
            extra = lookup["SavedDriveExtras"].data[index * 84 : (index + 1) * 84]

            values = {
                name: int.from_bytes(
                    record[offset : offset + size], "little", signed=True
                )
                for name, (offset, size) in _PACKED.items()
            }
            values.update(
                {
                    name: int.from_bytes(
                        extra[offset : offset + size], "little", signed=True
                    )
                    for name, (offset, size) in _EXTRAS.items()
                }
            )

            values["accuracy"] = values["gap"] & 15
            values["method"] = values["gap"] >> 4
            values["reduce_speed"] = int(values["reduce_speed_inverse"] == 0)

            name = names[index] or f"Saved drive {index + 1}"
            result.append(DriveCandidate(name, _map(values, name, notes)))

    return tuple(result)
