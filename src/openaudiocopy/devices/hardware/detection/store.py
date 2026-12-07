"""Atomic CFG records keyed by the full drive, firmware and read-path identity."""

import configparser
import hashlib
import io
import json
import logging
import os
import tempfile
from dataclasses import asdict
from pathlib import Path

from openaudiocopy.core.models.read_command import ReadMethod
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.persistence.records import RecordCodec

from ..capabilities import CacheMethod, CacheRule, HardwareIdentity
from .model import (
    CacheDetection,
    CacheTiming,
    DriveDetection,
    DriveOptions,
    DriveRecord,
    Finding,
    Outcome,
    SelectableSpeeds,
)

# A full set of cache timings needs about 350 kB; a usual run needs far less.
MAX_BYTES = 1024 * 1024
logger = logging.getLogger(__name__)


def encode(record: DriveRecord) -> bytes:
    result = record.detection
    if result.identity is None:
        raise ValueError(
            "Complete drive and firmware identity is needed to save detection"
        )
    parser = configparser.ConfigParser(interpolation=None)
    parser["identity"] = {
        key: json.dumps(value) for key, value in asdict(result.identity).items()
    }
    parser["detection"] = {
        "version": str(result.version),
        "completed_at": result.completed_at,
        "media_fingerprint": result.media_fingerprint,
    }
    for name, finding in (
        ("cache", result.cache.caching),
        ("accurate_stream", result.accurate_stream),
        ("c2_support", result.c2_support),
    ):
        parser[name] = {
            "outcome": finding.outcome.value,
            "reason": json.dumps(finding.reason),
            "observations": str(finding.observations),
        }
    parser["cache.timings"] = {
        "data": RecordCodec(CacheTiming).encode(result.cache.timings),
    }
    rule = result.cache.rule
    if rule is not None:
        parser["cache.rule"] = {
            "method": rule.method.value,
            "eviction_sectors": str(rule.eviction_sectors),
            "read_ahead_sectors": str(rule.read_ahead_sectors),
            "max_read_sectors": str(rule.max_read_sectors),
        }
    parser["settings"] = {
        key: str(value) for key, value in asdict(record.options).items()
    }
    parser["selectable_speeds"] = {
        "data": RecordCodec(SelectableSpeeds).encode(result.selectable_speeds),
    }
    if result.lead_out_method is not None:
        parser["edges"] = {"lead_out_method": result.lead_out_method.value}
    if result.overread is not None:
        parser["overread"] = {
            "outcome": result.overread.outcome.value,
            "reason": json.dumps(result.overread.reason),
            "observations": str(result.overread.observations),
        }
    text = io.StringIO()
    parser.write(text)
    data = text.getvalue().encode("utf-8")
    if len(data) > MAX_BYTES:
        raise ValueError("Drive settings exceed the size limit")
    return data


def decode(data: bytes) -> DriveRecord:
    if len(data) > MAX_BYTES:
        raise ValueError("Drive settings exceed the size limit")
    parser = configparser.ConfigParser(
        interpolation=None, strict=True, empty_lines_in_values=False
    )
    try:
        parser.read_string(data.decode("utf-8"))
        required = {
            "identity",
            "detection",
            "cache",
            "accurate_stream",
            "c2_support",
            "cache.timings",
            "settings",
            "selectable_speeds",
        }
        if (
            parser.defaults()
            or not required <= set(parser.sections())
            or set(parser.sections()) - required - {"cache.rule", "overread", "edges"}
        ):
            raise ValueError("Invalid drive settings sections")

        def section(name: str, keys: tuple[str, ...]) -> configparser.SectionProxy:
            value = parser[name]
            if set(value) != set(keys):
                raise ValueError(f"Invalid {name} fields")
            return value

        def text(value: str) -> str:
            result = json.loads(value)
            if not isinstance(result, str):
                raise ValueError("Expected a text field")
            return result

        identity = section("identity", ("model", "firmware", "transport", "connection"))
        key = HardwareIdentity(
            model=text(identity["model"]),
            firmware=text(identity["firmware"]),
            transport=text(identity["transport"]),
            connection=text(identity["connection"]),
        )
        header = section("detection", ("version", "completed_at", "media_fingerprint"))

        def finding(name: str) -> Finding:
            value = section(name, ("outcome", "reason", "observations"))
            return Finding(
                Outcome(value["outcome"]),
                text(value["reason"]),
                int(value["observations"]),
            )

        rule = None
        if "cache.rule" in parser:
            value = section(
                "cache.rule",
                (
                    "method",
                    "eviction_sectors",
                    "read_ahead_sectors",
                    "max_read_sectors",
                ),
            )
            rule = CacheRule(
                method=CacheMethod(value["method"]),
                eviction_sectors=SectorCount(int(value["eviction_sectors"])),
                read_ahead_sectors=SectorCount(int(value["read_ahead_sectors"])),
                max_read_sectors=SectorCount(int(value["max_read_sectors"])),
            )
        cache_timings = RecordCodec(CacheTiming).decode(
            section("cache.timings", ("data",))["data"], tuple
        )
        cache = CacheDetection(finding("cache"), rule, timings=cache_timings)

        speed_text = section("selectable_speeds", ("data",))["data"]
        selectable = None
        if speed_text != "null":
            selectable = RecordCodec(SelectableSpeeds).decode(
                speed_text, SelectableSpeeds
            )

        result = DriveDetection(
            identity=key,
            completed_at=header["completed_at"],
            media_fingerprint=header["media_fingerprint"],
            cache=cache,
            accurate_stream=finding("accurate_stream"),
            c2_support=finding("c2_support"),
            selectable_speeds=selectable,
            overread=finding("overread") if "overread" in parser else None,
            lead_out_method=(
                ReadMethod(section("edges", ("lead_out_method",))["lead_out_method"])
                if "edges" in parser
                else None
            ),
            version=int(header["version"]),
        )
        settings = section("settings", ("accurate_stream", "caches_audio", "use_c2"))

        def choice(name: str) -> bool | None:
            return {"None": None, "False": False, "True": True}[settings[name]]

        use_c2 = choice("use_c2")
        if use_c2 is None:
            raise ValueError("The C2 choice must be yes or no")
        options = DriveOptions(
            accurate_stream=choice("accurate_stream"),
            caches_audio=choice("caches_audio"),
            use_c2=use_c2,
        )
        return DriveRecord(result, options)
    except (configparser.Error, KeyError, UnicodeError, TypeError) as error:
        raise ValueError("Malformed drive settings") from error


class CapabilityStore:
    """User-owned measured results and explicit settings; no approval list."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def path(self, identity: HardwareIdentity) -> Path:
        key = json.dumps(asdict(identity), sort_keys=True).encode()
        return self.directory / f"{hashlib.sha256(key).hexdigest()}.cfg"

    def load(self, identity: HardwareIdentity | None) -> DriveRecord | None:
        if identity is None:
            return None
        path = self.path(identity)
        try:
            with path.open("rb") as source:
                data = source.read(MAX_BYTES + 1)
        except FileNotFoundError:
            return None
        try:
            record = decode(data)
            if record.detection.identity != identity:
                raise ValueError(
                    "Saved detection does not match this drive and firmware"
                )
        except ValueError as error:
            # Invalid detection must disable its settings, not hide an inserted
            # CD or prevent the user from running detection again.
            logger.warning("Could not load saved drive tests at %s: %s", path, error)
            return None

        return record

    def prepare(self, record: DriveRecord) -> tuple[Path, bytes]:
        """The file that holds this record, for saving it with other settings."""
        data = encode(record)
        identity = record.detection.identity
        assert identity is not None
        return self.path(identity), data

    def save(self, record: DriveRecord) -> None:
        data = encode(record)
        identity = record.detection.identity
        assert identity is not None
        path = self.path(identity)
        self.directory.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".drive-", dir=self.directory)
        try:
            with os.fdopen(fd, "wb") as target:
                target.write(data)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
