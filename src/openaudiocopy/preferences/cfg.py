"""Version-one INI profiles with literal templates and atomic file replacement."""

import configparser
import io
import json
import logging
import os
import tempfile
from pathlib import Path

from .fields import SettingValue
from .model import DrivePreset, Profile, SettingsSnapshot
from .output_presets import preset_values, read_preset
from .schema import FIELDS

MAX_PROFILE_BYTES = 2 * 1024 * 1024
logger = logging.getLogger(__name__)


def _parser() -> configparser.ConfigParser:
    return configparser.ConfigParser(
        interpolation=None, strict=True, empty_lines_in_values=False
    )


def _text(value: str) -> str:
    decoded = json.loads(value) if value.startswith('"') else value
    if not isinstance(decoded, str):
        raise ValueError("Expected text")

    return decoded


def _value(key: str, text: str) -> SettingValue:
    default = FIELDS[key].default

    if isinstance(default, str):
        value: SettingValue = _text(text)
    elif isinstance(default, bool):
        if text.lower() not in ("true", "false"):
            raise ValueError(f"{key}: use true or false")

        value = text.lower() == "true"
    elif isinstance(default, int):
        value = int(text)
    else:
        value = float(text)

    return FIELDS[key].validate(key, value)


def decode_profile(data: bytes) -> Profile:
    if len(data) > MAX_PROFILE_BYTES:
        raise ValueError("Profile exceeds the size limit")

    parser = _parser()

    try:
        parser.read_string(data.decode("utf-8-sig"))

        if parser.defaults() or set(parser["profile"]) != {"version", "name"}:
            raise ValueError("Invalid profile header")

        if parser["profile"]["version"] != "1":
            raise ValueError("Unsupported native profile version")

        name = _text(parser["profile"]["name"])
        values: dict[str, SettingValue] = {}
        # Settings a later version removed. Nothing reads them any more, so
        # they are left out, and the next save no longer writes them.
        retired: list[str] = []
        drives: dict[int, dict[str, SettingValue]] = {}
        drive_headers: dict[int, tuple[str, str | None]] = {}
        outputs = {}

        for section in parser.sections():
            if section == "profile":
                continue

            if section.startswith("output."):
                index = section.removeprefix("output.")
                if not index.isdigit() or str(int(index)) != index or int(index) >= 16:
                    raise ValueError("Invalid output preset section")
                outputs[int(index)] = read_preset(
                    {key: json.loads(value) for key, value in parser[section].items()}
                )
                continue

            pieces = section.split(".")
            destination = values

            if pieces[0] == "device":
                if (
                    len(pieces) < 2
                    or not pieces[1].isdigit()
                    or not 0 <= int(pieces[1]) < 32
                ):
                    raise ValueError("Invalid drive preset section")

                index = int(pieces[1])
                if pieces[1] != str(index):
                    raise ValueError(
                        "Drive preset indexes must use decimal digits "
                        "without leading zeros"
                    )

                if len(pieces) == 2:
                    header = parser[section]
                    if set(header) - {"name", "device_id"} or "name" not in header:
                        raise ValueError("Invalid drive preset header")

                    drive_headers[index] = (
                        _text(header["name"]),
                        _text(header["device_id"]) if "device_id" in header else None,
                    )

                    continue

                destination = drives.setdefault(index, {})
                pieces = ["drive", *pieces[2:]]

            for option, text in parser[section].items():
                key = "/".join([*pieces, option])
                if key not in FIELDS:
                    retired.append(key)
                    continue
                destination[key] = _value(key, text)

        if set(drives) - set(drive_headers):
            raise ValueError("Drive preset is missing its header")
        if retired:
            logger.info(
                "Profile %s: left out settings that no longer exist: %s",
                name,
                ", ".join(sorted(set(retired))),
            )

        presets = tuple(
            DrivePreset(label, SettingsSnapshot(drives.get(index, {})), device)
            for index, (label, device) in sorted(drive_headers.items())
        )
        if sorted(outputs) != list(range(len(outputs))):
            raise ValueError("Output presets must be numbered consecutively")
        return Profile(
            name,
            SettingsSnapshot(values),
            presets,
            tuple(outputs[i] for i in sorted(outputs)),
        )
    except (configparser.Error, UnicodeError, KeyError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid native profile") from exc


def encode_profile(profile: Profile) -> bytes:
    parser = _parser()
    parser["profile"] = {
        "version": "1",
        "name": json.dumps(profile.name, ensure_ascii=False),
    }

    def add(values: dict[str, SettingValue], prefix: str = "") -> None:
        for key, value in sorted(values.items()):
            group, option = key.rsplit("/", 1)
            section = prefix + group.replace("/", ".")

            if section not in parser:
                parser.add_section(section)

            parser[section][option] = json.dumps(
                value, ensure_ascii=False, allow_nan=False
            )

    add(profile.settings.resolved())

    for index, preset in enumerate(profile.outputs):
        parser[f"output.{index}"] = {
            key: json.dumps(value, ensure_ascii=False)
            for key, value in preset_values(preset).items()
        }

    for index, drive in enumerate(profile.drives):
        section = f"device.{index}"
        parser[section] = {"name": json.dumps(drive.name, ensure_ascii=False)}

        if drive.device_id is not None:
            parser[section]["device_id"] = json.dumps(
                drive.device_id, ensure_ascii=False
            )

        add(
            {
                key.removeprefix("drive/"): value
                for key, value in drive.settings.values.items()
            },
            section + ".",
        )

    stream = io.StringIO()
    stream.write(
        "# OpenAudioCopy profile. Quoted strings use JSON escapes; "
        "% templates are literal.\n"
    )
    parser.write(stream)
    data = stream.getvalue().encode("utf-8")
    if len(data) > MAX_PROFILE_BYTES:
        raise ValueError("Profile exceeds the size limit")

    return data


def load_profile(path: Path) -> Profile:
    with path.open("rb") as stream:
        return decode_profile(stream.read(MAX_PROFILE_BYTES + 1))


def save_profile(path: Path, profile: Profile) -> None:
    data = encode_profile(profile)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None

    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent,
            prefix=".profile-",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
