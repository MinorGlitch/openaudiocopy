"""Bounded sequential reads for the verified complete and public typed layouts.

The data table describes wire lengths only. Semantic conversions live separately.
All bytes and fields in this module are transient and must not enter native storage.
"""

import json
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from openaudiocopy.preferences.cfg import MAX_PROFILE_BYTES

_LAYOUTS = json.loads(
    files(__package__).joinpath("layouts.json").read_text(encoding="utf-8")
)
_CATEGORIES = {
    ".cfg": "complete",
    ".cfe": "extraction",
    ".cfw": "editor",
    ".cfc": "compression",
}
_OLD_COUNTS = {"extraction": 68, "editor": 41, "compression": 51}


@dataclass(frozen=True, slots=True)
class WireField:
    name: str
    data: bytes
    text: bool = False

    def integer(self, *, signed: bool = True) -> int:
        if len(self.data) not in (1, 2, 4, 8):
            raise ValueError("Unsupported scalar width")

        return int.from_bytes(self.data, "little", signed=signed)

    def string(self) -> str:
        if len(self.data) % 2:
            raise ValueError("Incomplete UTF-16 code unit")

        end = next(
            (i for i in range(0, len(self.data), 2) if self.data[i : i + 2] == b"\0\0"),
            len(self.data),
        )
        return self.data[:end].decode("utf-16-le")


class Cursor:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.position = 0

    def take(self, size: int) -> bytes:
        if size < 0 or self.position + size > len(self.data):
            raise ValueError(f"Incomplete EAC profile at byte {self.position}")

        start = self.position
        self.position += size
        return self.data[start : self.position]

    def text(self, capacity: int) -> bytes:
        start = self.position

        for _ in range(capacity // 2):
            if self.take(2) == b"\0\0":
                return self.data[start : self.position]

        raise ValueError(f"Unterminated EAC profile string at byte {start}")


def read_fields(path: Path) -> tuple[WireField, ...]:
    with path.open("rb") as stream:
        data = stream.read(MAX_PROFILE_BYTES + 1)

    return decode_fields(data, path.suffix.lower())


def decode_fields(data: bytes, suffix: str) -> tuple[WireField, ...]:
    if len(data) > MAX_PROFILE_BYTES:
        raise ValueError("EAC profile exceeds the size limit")

    cursor = Cursor(data)
    header = cursor.take(16)
    if header not in ("EACV1000".encode("utf-16-le"), "EACV1300".encode("utf-16-le")):
        raise ValueError("Unsupported EAC profile header")

    version = header.decode("utf-16-le")[4:]

    if suffix == ".cfd":
        names = WireField("TypedDriveNames", cursor.take(2048))
        count = int.from_bytes(cursor.take(4), "little", signed=True)
        if not 0 <= count <= 32:
            raise ValueError("Unsupported saved-drive count")

        result = [names]
        result.extend(
            WireField("TypedDriveSettings", cursor.take(62)) for _ in range(count)
        )
        result.extend(
            WireField("TypedDriveAccurateRip", cursor.take(129)) for _ in range(count)
        )
    else:
        category = _CATEGORIES.get(suffix)
        if category is None:
            raise ValueError("Use an EAC .cfg, .cfd, .cfe, .cfw or .cfc profile")

        complete = category == "complete"
        definitions = _LAYOUTS[f"complete_{version}" if complete else category]

        if complete:
            definitions = definitions[1:]  # Header was already consumed.
        elif version == "1000":
            definitions = definitions[: _OLD_COUNTS[category]]

        counts = {"codec_count": 0, "host_count": 0, "excluded_count": 0}
        result = []

        for name, size, repeat, text in definitions:
            if isinstance(size, str):
                count_name, width = size.split("*")
                size = counts[count_name] * int(width)

            repeats = counts[repeat] if isinstance(repeat, str) else repeat

            for _ in range(repeats):
                raw = cursor.text(size) if text and not complete else cursor.take(size)
                value = WireField(name, raw, text)
                result.append(value)

                if name == "InitialSettingsBlock":
                    count = int.from_bytes(raw[528:532], "little", signed=True)
                    if not 0 <= count <= 256:
                        raise ValueError("Unsupported codec count")

                    counts["codec_count"] = count

                count_fields = {
                    "CodecCount": ("codec_count", 256),
                    "HostCount": ("host_count", 64),
                    "ExcludedPluginCount": ("excluded_count", 64),
                    "SavedDriveCount": ("drive_count", 32),
                }

                if name in count_fields:
                    key, maximum = count_fields[name]
                    count = value.integer()
                    if not 0 <= count <= maximum:
                        raise ValueError(f"Unsupported EAC {key}")

                    counts[key] = count

                if name == "HostCount" and complete:
                    old_size = 0x6EBC if version == "1000" else 0x7AD7
                    old_size += 340 * counts["codec_count"] + 512 * counts["host_count"]

                    if len(data) == old_size:
                        raise ValueError(
                            "Incomplete historical EAC profile layout is unsupported"
                        )

    if cursor.position != len(data):
        result.append(WireField("UnsupportedExtension", b""))

    return tuple(result)
