"""OpenAudioCopy connection nicknames; never change hardware-reported names."""

import configparser
import hashlib
import io
import json
from pathlib import Path

from openaudiocopy.devices.hardware.interfaces import DeviceListing


def drive_key(device: DeviceListing) -> str:
    identity = device.naming_id or device.info.identifier
    # The virtual drive's display name includes the currently inserted album.
    model = "" if device.info.virtual else device.info.name
    return hashlib.sha256(f"{identity}\0{model}".encode()).hexdigest()


def validate_name(name: str) -> str:
    name = name.strip()
    if len(name) > 80 or any(not char.isprintable() for char in name):
        raise ValueError("Drive names must be at most 80 printable characters")
    return name


class DriveNames:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.values = self.read()

    def read(self) -> dict[str, str]:
        try:
            with self.path.open("rb") as source:
                data = source.read(65537)
        except FileNotFoundError:
            return {}
        if len(data) > 65536:
            raise ValueError("Drive names exceed the size limit")
        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read_string(data.decode("utf-8"))
            if parser.defaults() or parser.sections() != ["drives"]:
                raise ValueError("Invalid drive names file")
            values = {key: json.loads(value) for key, value in parser["drives"].items()}
            self.encode(values)
            return values
        except (configparser.Error, UnicodeError, TypeError) as error:
            raise ValueError("Invalid drive names file") from error

    @staticmethod
    def encode(values: dict[str, str]) -> bytes:
        if len(values) > 128:
            raise ValueError("Too many saved drive names")
        parser = configparser.ConfigParser(interpolation=None)
        parser["drives"] = {}
        for key, value in sorted(values.items()):
            if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
                raise ValueError("Invalid drive name identity")
            if not isinstance(value, str) or validate_name(value) != value or not value:
                raise ValueError("Invalid drive name")
            parser["drives"][key] = json.dumps(value, ensure_ascii=False)
        stream = io.StringIO()
        parser.write(stream)
        data = stream.getvalue().encode("utf-8")
        if len(data) > 65536:
            raise ValueError("Drive names exceed the size limit")
        return data

    def name(self, device: DeviceListing) -> str:
        return self.values.get(drive_key(device), "")

    def label(self, device: DeviceListing) -> str:
        name = self.name(device)
        if name:
            return f"{name} — {device.info.name}"
        return device.info.name
