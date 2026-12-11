"""Per-recorder sample corrections, tied to device identity and firmware."""

import configparser
import hashlib
import io
import json
import re
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path

from openaudiocopy.core.offsets import write_offset
from openaudiocopy.core.writing.offset_test_disc import MEASURE_LIMIT
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.preferences.commit import save_group

MAX_BYTES = 32768


class WriterOffsetOrigin(StrEnum):
    MANUAL = "manual"
    CALIBRATED = "calibrated"


@dataclass(frozen=True, slots=True)
class WriterOffset:
    identity: HardwareIdentity
    frames: int
    origin: WriterOffsetOrigin = WriterOffsetOrigin.MANUAL
    test_id: str | None = None
    reader_identity: HardwareIdentity | None = None
    read_correction: int | None = None
    measured_frames: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.identity, HardwareIdentity):
            raise ValueError("Writer correction needs a drive identity")
        if type(self.frames) is not int or abs(self.frames) > 999999:
            raise ValueError("Invalid writer correction")
        if not isinstance(self.origin, WriterOffsetOrigin):
            raise ValueError("Unknown writer correction source")
        details = (
            self.test_id,
            self.reader_identity,
            self.read_correction,
            self.measured_frames,
        )
        if self.origin == WriterOffsetOrigin.MANUAL:
            if any(value is not None for value in details):
                raise ValueError("A manual writer correction has no calibration")
            return

        if self.test_id is None or not isinstance(
            self.reader_identity, HardwareIdentity
        ):
            raise ValueError("A calibrated writer correction needs its test and reader")
        if not re.fullmatch(r"[a-f0-9]{32}", self.test_id):
            raise ValueError("Invalid offset test identifier")
        if type(self.read_correction) is not int or abs(self.read_correction) > 999999:
            raise ValueError("Calibration needs a known reader correction")
        if (
            type(self.measured_frames) is not int
            or abs(self.measured_frames) > MEASURE_LIMIT
        ):
            raise ValueError("Invalid measured test displacement")
        if self.frames != write_offset(self.measured_frames, self.read_correction):
            raise ValueError("Writer correction differs from its calibration")


def encode(record: WriterOffset) -> bytes:
    parser = configparser.ConfigParser(interpolation=None)
    # Format 2: frames is EAC's write offset (combined minus read offset).
    # Format 1 held its negative and is set aside, not reinterpreted.
    parser["format"] = {"version": "2"}
    parser["writer"] = {
        key: json.dumps(value) for key, value in asdict(record.identity).items()
    }
    parser["offset"] = {
        "frames": json.dumps(record.frames),
        "origin": record.origin.value,
    }
    if record.origin == WriterOffsetOrigin.CALIBRATED:
        assert record.reader_identity is not None
        parser["reader"] = {
            key: json.dumps(value)
            for key, value in asdict(record.reader_identity).items()
        }
        parser["calibration"] = {
            "test_id": json.dumps(record.test_id),
            "read_correction": json.dumps(record.read_correction),
            "measured_frames": json.dumps(record.measured_frames),
        }
    output = io.StringIO()
    parser.write(output)
    data = output.getvalue().encode()
    if len(data) > MAX_BYTES:
        raise ValueError("Writer-offset record exceeds its size limit")
    return data


def decode(data: bytes) -> WriterOffset:
    if len(data) > MAX_BYTES:
        raise ValueError("Writer-offset record exceeds its size limit")
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(data.decode("utf-8"))
        if (
            parser.defaults()
            or dict(parser["format"]) != {"version": "2"}
            or set(parser["offset"]) != {"frames", "origin"}
        ):
            raise ValueError("Unsupported writer-offset format")
        origin = WriterOffsetOrigin(parser["offset"]["origin"])
        sections = {"format", "writer", "offset"}
        if origin == WriterOffsetOrigin.CALIBRATED:
            sections.update(("reader", "calibration"))
        if set(parser.sections()) != sections:
            raise ValueError("Unknown writer-offset sections")

        identity = HardwareIdentity(
            **{key: json.loads(value) for key, value in parser["writer"].items()}
        )
        test_id = None
        reader_identity = None
        read_correction = None
        measured_frames = None
        if origin == WriterOffsetOrigin.CALIBRATED:
            if set(parser["calibration"]) != {
                "test_id",
                "read_correction",
                "measured_frames",
            }:
                raise ValueError("Invalid writer calibration fields")
            test_id = json.loads(parser["calibration"]["test_id"])
            read_correction = json.loads(parser["calibration"]["read_correction"])
            measured_frames = json.loads(parser["calibration"]["measured_frames"])
            reader_identity = HardwareIdentity(
                **{key: json.loads(value) for key, value in parser["reader"].items()}
            )
        return WriterOffset(
            identity=identity,
            frames=json.loads(parser["offset"]["frames"]),
            origin=origin,
            test_id=test_id,
            reader_identity=reader_identity,
            read_correction=read_correction,
            measured_frames=measured_frames,
        )
    except (configparser.Error, KeyError, UnicodeError, TypeError) as error:
        raise ValueError("Malformed writer-offset record") from error


class WriterOffsetStore:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def path(self, identity: HardwareIdentity) -> Path:
        key = json.dumps(asdict(identity), sort_keys=True).encode()
        return self.directory / f"{hashlib.sha256(key).hexdigest()}.cfg"

    def load(self, identity: HardwareIdentity | None) -> WriterOffset | None:
        if identity is None:
            return None
        path = self.path(identity)
        try:
            with path.open("rb") as source:
                record = decode(source.read(MAX_BYTES + 1))
        except FileNotFoundError:
            return None
        except ValueError:
            # A record OAC can no longer read, such as one saved with the old
            # sign, is set aside, and the writer is treated as not set up.
            path.replace(path.with_suffix(".unreadable"))
            return None
        if record.identity != identity:
            raise ValueError("Writer offset belongs to another drive or firmware")
        return record

    def saved(self) -> Iterator[WriterOffset]:
        """Every recorder's readable record; unreadable ones are left for load."""
        for path in sorted(self.directory.glob("*.cfg")):
            try:
                with path.open("rb") as source:
                    record = decode(source.read(MAX_BYTES + 1))
            except OSError, ValueError:
                continue
            if path == self.path(record.identity):
                yield record

    def prepare(self, record: WriterOffset) -> tuple[Path, bytes]:
        return self.path(record.identity), encode(record)

    def save(self, record: WriterOffset) -> None:
        save_group((self.prepare(record),))
