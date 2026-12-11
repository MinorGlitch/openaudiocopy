"""Drive Options values saved for one drive, as EAC keeps them per drive.

The read offset, detected features, gap settings and writer offset already
have their own per-drive records. This store holds the rest of Drive Options.
A drive without a record uses the general values, which act as defaults.
"""

import configparser
import hashlib
import io
import json
import logging
from collections.abc import Iterator, Mapping
from dataclasses import asdict
from pathlib import Path

from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.preferences.commit import save_group
from openaudiocopy.preferences.fields import SettingValue
from openaudiocopy.preferences.schema import FIELDS

MAX_BYTES = 32768
logger = logging.getLogger(__name__)

# Drive Options values kept per drive by this store.
PER_DRIVE_KEYS = (
    "drive/extraction/mode",
    "drive/extraction/disable_cache",
    # Used for a drive without saved feature detection; a detected drive
    # keeps its feature choices with its detection results.
    "drive/extraction/accurate_stream",
    "drive/read/spin_up",
    "drive/read/command",
    "drive/read/method",
    "drive/read/big_endian",
    "drive/read/swap_channels",
    "drive/read/cd_text",
    "drive/read/vendor_commands",
    "drive/offset/mode",
    "drive/offset/combined_samples",
    "drive/offset/overread",
    "drive/offset/speed_kbps",
    "drive/offset/reduce_speed",
    "drive/offset/accuraterip",
    "drive/writer/eject_mode",
    "drive/writer/write_codes",
    "drive/writer/write_cd_text",
)


def encode(identity: HardwareIdentity, values: Mapping[str, SettingValue]) -> bytes:
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str  # type: ignore[assignment, method-assign]
    parser["identity"] = {
        key: json.dumps(value) for key, value in asdict(identity).items()
    }
    parser["settings"] = {}
    for key in PER_DRIVE_KEYS:
        if key in values:
            parser["settings"][key] = json.dumps(FIELDS[key].validate(key, values[key]))
    output = io.StringIO()
    parser.write(output)
    data = output.getvalue().encode()
    if len(data) > MAX_BYTES:
        raise ValueError("Drive settings exceed their size limit")
    return data


def decode(data: bytes) -> tuple[HardwareIdentity, dict[str, SettingValue]]:
    if len(data) > MAX_BYTES:
        raise ValueError("Drive settings exceed their size limit")
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str  # type: ignore[assignment, method-assign]
    try:
        parser.read_string(data.decode("utf-8"))
        if set(parser.sections()) != {"identity", "settings"}:
            raise ValueError("Unknown drive settings sections")
        identity = HardwareIdentity(
            **{key: json.loads(value) for key, value in parser["identity"].items()}
        )
        values: dict[str, SettingValue] = {}
        for key, text in parser["settings"].items():
            if key not in PER_DRIVE_KEYS:
                # A value this version no longer keeps per drive is dropped.
                logger.info("Dropping unknown drive setting %s", key)
                continue
            values[key] = FIELDS[key].validate(key, json.loads(text))
        return identity, values
    except (configparser.Error, json.JSONDecodeError, UnicodeError, TypeError) as error:
        raise ValueError("Malformed drive settings") from error


class DriveSettingsStore:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def path(self, identity: HardwareIdentity) -> Path:
        key = json.dumps(asdict(identity), sort_keys=True).encode()
        return self.directory / f"{hashlib.sha256(key).hexdigest()}.cfg"

    def load(self, identity: HardwareIdentity | None) -> dict[str, SettingValue]:
        """The drive's own values; empty when it has none or they are unreadable.

        An unreadable record is set aside, so the drive falls back to the
        general values instead of failing every read.
        """
        if identity is None:
            return {}
        path = self.path(identity)
        try:
            with path.open("rb") as source:
                saved, values = decode(source.read(MAX_BYTES + 1))
        except FileNotFoundError:
            return {}
        except ValueError as error:
            logger.warning(
                "Setting aside unreadable drive settings %s: %s", path, error
            )
            path.replace(path.with_suffix(".unreadable"))
            return {}
        if saved != identity:
            raise ValueError("Saved drive settings belong to another drive or firmware")
        return values

    def saved(self) -> Iterator[tuple[HardwareIdentity, dict[str, SettingValue]]]:
        """Every drive's readable values; unreadable ones are left for load."""
        for path in sorted(self.directory.glob("*.cfg")):
            try:
                with path.open("rb") as source:
                    identity, values = decode(source.read(MAX_BYTES + 1))
            except OSError, ValueError:
                continue
            if path == self.path(identity):
                yield identity, values

    def prepare(
        self, identity: HardwareIdentity, values: Mapping[str, SettingValue]
    ) -> tuple[Path, bytes]:
        return self.path(identity), encode(identity, values)

    def save(
        self, identity: HardwareIdentity, values: Mapping[str, SettingValue]
    ) -> None:
        save_group((self.prepare(identity, values),))


def drive_values(values: Mapping[str, SettingValue]) -> dict[str, SettingValue]:
    """The per-drive part of a set of Drive Options values."""
    return {key: value for key, value in values.items() if key in PER_DRIVE_KEYS}
