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

from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.persistence.records import RecordCodec

from ..capabilities import CacheMethod, CacheRule, HardwareIdentity
from .model import (
    CacheChoice,
    CacheDetection,
    Choice,
    DriveDetection,
    DriveOptions,
    DriveRecord,
    Finding,
    Outcome,
    ReadFormatTimings,
)

MAX_BYTES = 65536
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
        ("c2_reliable", result.c2_reliable),
        ("c2_cache", result.c2_cache.caching),
    ):
        parser[name] = {
            "outcome": finding.outcome.value,
            "reason": json.dumps(finding.reason),
            "observations": str(finding.observations),
        }
    for name, cache in (
        ("cache.rule", result.cache),
        ("c2_cache.rule", result.c2_cache),
    ):
        if cache.rule is not None:
            if cache.rule.tested_speeds is None:
                raise ValueError("Detected cache settings require tested read speeds")
            parser[name] = {
                "method": cache.rule.method.value,
                "eviction_sectors": str(cache.rule.eviction_sectors),
                "read_ahead_sectors": str(cache.rule.read_ahead_sectors),
                "max_read_sectors": str(cache.rule.max_read_sectors),
                "tested_speeds": json.dumps(cache.rule.tested_speeds),
            }
    parser["settings"] = {
        key: str(value) for key, value in asdict(record.options).items()
    }
    parser["read_timings"] = {
        "data": RecordCodec(ReadFormatTimings).encode(result.read_timings),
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
            "c2_reliable",
            "c2_cache",
            "settings",
            "read_timings",
        }
        if (
            parser.defaults()
            or not required <= set(parser.sections())
            or set(parser.sections()) - required - {"cache.rule", "c2_cache.rule"}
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

        identity = section(
            "identity", ("device_id", "model", "firmware", "transport", "environment")
        )
        key = HardwareIdentity(
            device_id=text(identity["device_id"]),
            model=text(identity["model"]),
            firmware=text(identity["firmware"]),
            transport=text(identity["transport"]),
            environment=text(identity["environment"]),
        )
        header = section("detection", ("version", "completed_at", "media_fingerprint"))

        def finding(name: str) -> Finding:
            value = section(name, ("outcome", "reason", "observations"))
            return Finding(
                Outcome(value["outcome"]),
                text(value["reason"]),
                int(value["observations"]),
            )

        def cache(name: str) -> CacheDetection:
            rule = None
            if name + ".rule" in parser:
                value = section(
                    name + ".rule",
                    (
                        "method",
                        "eviction_sectors",
                        "read_ahead_sectors",
                        "max_read_sectors",
                        "tested_speeds",
                    ),
                )
                speeds = json.loads(value["tested_speeds"])
                if not isinstance(speeds, list):
                    raise ValueError("Expected cache-tested speed requests")
                rule = CacheRule(
                    method=CacheMethod(value["method"]),
                    eviction_sectors=SectorCount(int(value["eviction_sectors"])),
                    read_ahead_sectors=SectorCount(int(value["read_ahead_sectors"])),
                    max_read_sectors=SectorCount(int(value["max_read_sectors"])),
                    tested_speeds=tuple(speeds),
                )
            return CacheDetection(finding(name), rule)

        timing_text = section("read_timings", ("data",))["data"]
        timings = None
        if timing_text != "null":
            timings = RecordCodec(ReadFormatTimings).decode(
                timing_text, ReadFormatTimings
            )
        result = DriveDetection(
            identity=key,
            completed_at=header["completed_at"],
            media_fingerprint=header["media_fingerprint"],
            cache=cache("cache"),
            accurate_stream=finding("accurate_stream"),
            c2_support=finding("c2_support"),
            c2_reliable=finding("c2_reliable"),
            c2_cache=cache("c2_cache"),
            read_timings=timings,
            version=int(header["version"]),
        )
        settings = section(
            "settings",
            (
                "cache",
                "eviction_sectors",
                "read_ahead_sectors",
                "accurate_stream",
                "c2",
            ),
        )
        options = DriveOptions(
            cache=CacheChoice(settings["cache"]),
            eviction_sectors=int(settings["eviction_sectors"]),
            read_ahead_sectors=int(settings["read_ahead_sectors"]),
            accurate_stream=Choice(settings["accurate_stream"]),
            c2=Choice(settings["c2"]),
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
