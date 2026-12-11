"""Strict native CFG records; imported response bytes are never stored here."""

import configparser
import hashlib
import io
import json
import os
import tempfile
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path

from openaudiocopy.devices.hardware.capabilities import HardwareIdentity

from .model import DiscCalibration, DriveOffset, OffsetOrigin

MAX_BYTES = 32768
IDENTITY_KEYS = ("model", "firmware", "transport", "connection")


def encode(record: DriveOffset) -> bytes:
    parser = configparser.ConfigParser(interpolation=None)
    parser["format"] = {"version": "1"}
    parser["identity"] = {
        key: json.dumps(value) for key, value in asdict(record.identity).items()
    }
    parser["offset"] = {
        "frames": json.dumps(record.frames),
        "origin": record.origin.value,
        "published_frames": json.dumps(record.published_frames),
        "published_sha256": json.dumps(record.published_sha256),
        "published_confirmations": json.dumps(record.published_confirmations),
    }
    for index, item in enumerate(record.calibrations):
        parser[f"disc.{index}"] = {
            key: json.dumps(value) for key, value in asdict(item).items()
        }
    target = io.StringIO()
    parser.write(target)
    data = target.getvalue().encode()
    if len(data) > MAX_BYTES:
        raise ValueError("Drive offset record exceeds its size limit")
    return data


def decode(data: bytes) -> DriveOffset:
    if len(data) > MAX_BYTES:
        raise ValueError("Drive offset record exceeds its size limit")
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(data.decode("utf-8"))
        if (
            parser.defaults()
            or set(parser["format"]) != {"version"}
            or parser["format"]["version"] != "1"
        ):
            raise ValueError("Unsupported drive-offset format")
        if set(parser["identity"]) != set(IDENTITY_KEYS):
            raise ValueError("Invalid drive identity fields")
        identity = HardwareIdentity(
            **{key: json.loads(parser["identity"][key]) for key in IDENTITY_KEYS}
        )
        fields = parser["offset"]
        # A record looked up before the number of confirmations was saved
        # does not have it; it then counts as unknown.
        known = {"frames", "origin", "published_frames", "published_sha256"}
        if set(fields) not in (known, known | {"published_confirmations"}):
            raise ValueError("Unknown drive-offset fields")
        count = len(parser.sections()) - 3
        if not 0 <= count <= 10 or set(parser.sections()) != {
            "format",
            "identity",
            "offset",
            *(f"disc.{index}" for index in range(count)),
        }:
            raise ValueError("Unknown calibration sections")
        calibrations = []
        for index in range(count):
            section = parser[f"disc.{index}"]
            if set(section) != {
                "disc_id",
                "toc_hash",
                "source_sha256",
                "offsets",
                "tracks",
            }:
                raise ValueError("Invalid calibration fields")
            values = {key: json.loads(value) for key, value in section.items()}
            for key in ("offsets", "tracks"):
                if not isinstance(values[key], list):
                    raise ValueError(f"Expected calibration {key} list")
                values[key] = tuple(values[key])
            calibrations.append(DiscCalibration(**values))
        return DriveOffset(
            identity=identity,
            frames=json.loads(fields["frames"]),
            origin=OffsetOrigin(fields["origin"]),
            published_frames=json.loads(fields["published_frames"]),
            published_sha256=json.loads(fields["published_sha256"]),
            calibrations=tuple(calibrations),
            published_confirmations=json.loads(
                fields.get("published_confirmations", "null")
            ),
        )
    except (configparser.Error, KeyError, UnicodeError, TypeError) as error:
        raise ValueError("Malformed drive-offset record") from error


class OffsetStore:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def path(self, identity: HardwareIdentity) -> Path:
        key = json.dumps(asdict(identity), sort_keys=True).encode()
        return self.directory / f"{hashlib.sha256(key).hexdigest()}.cfg"

    def load(self, identity: HardwareIdentity | None) -> DriveOffset | None:
        if identity is None:
            return None
        try:
            with self.path(identity).open("rb") as source:
                record = decode(source.read(MAX_BYTES + 1))
        except FileNotFoundError:
            return None
        if record.identity != identity:
            raise ValueError("Saved offset belongs to another drive or firmware")
        return record

    def saved(self) -> Iterator[DriveOffset]:
        """Every drive's readable record; unreadable ones are left for load."""
        for path in sorted(self.directory.glob("*.cfg")):
            try:
                with path.open("rb") as source:
                    record = decode(source.read(MAX_BYTES + 1))
            except OSError, ValueError:
                continue
            if path == self.path(record.identity):
                yield record

    def prepare(self, record: DriveOffset) -> tuple[Path, bytes]:
        """The file that holds this record, for saving it with other settings."""
        return self.path(record.identity), encode(record)

    def save(self, record: DriveOffset) -> None:
        data = encode(record)
        self.directory.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".offset-", dir=self.directory)
        try:
            with os.fdopen(descriptor, "wb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.path(record.identity))
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
