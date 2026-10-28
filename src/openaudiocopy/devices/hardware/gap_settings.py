"""Per-drive choices and last successful method; calibration remains disc-local."""

import configparser
import hashlib
import io
import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from openaudiocopy.core.layout.settings import GapAccuracy, GapMethod, GapSettings

from .capabilities import HardwareIdentity


@dataclass(frozen=True, slots=True)
class GapRecord:
    settings: GapSettings = GapSettings()
    preferred: GapMethod | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.settings, GapSettings):
            raise ValueError("Invalid gap settings record")
        if self.preferred is not None and not isinstance(self.preferred, GapMethod):
            raise ValueError("Invalid detected gap method")
        if self.preferred is not None and self.preferred not in (
            GapMethod.A,
            GapMethod.B,
            GapMethod.C,
        ):
            raise ValueError("Invalid detected gap method")


class GapSettingsStore:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _path(self, identity: HardwareIdentity) -> Path:
        data = json.dumps(asdict(identity), sort_keys=True).encode()
        return self.directory / f"{hashlib.sha256(data).hexdigest()}.cfg"

    def load(self, identity: HardwareIdentity | None) -> GapRecord | None:
        if identity is None:
            return None
        try:
            with self._path(identity).open("rb") as stream:
                raw = stream.read(16385)
        except FileNotFoundError:
            return None
        if len(raw) > 16384:
            raise ValueError("Drive gap settings exceed the size limit")
        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read_string(raw.decode("utf-8"))
            if parser.defaults() or set(parser.sections()) != {"drive", "gaps"}:
                raise ValueError("Invalid drive gap settings sections")
            if set(parser["drive"]) != {"identity"} or set(parser["gaps"]) != {
                "method",
                "accuracy",
                "preferred",
            }:
                raise ValueError("Invalid drive gap settings fields")
            if json.loads(parser["drive"]["identity"]) != asdict(identity):
                raise ValueError("Gap settings do not match this drive and firmware")
            gaps = parser["gaps"]
            return GapRecord(
                settings=GapSettings(
                    GapMethod(gaps["method"]), GapAccuracy(gaps["accuracy"])
                ),
                preferred=GapMethod(gaps["preferred"]) if gaps["preferred"] else None,
            )
        except (configparser.Error, KeyError, UnicodeError, TypeError) as error:
            raise ValueError("Malformed drive gap settings") from error

    def prepare(
        self, identity: HardwareIdentity, record: GapRecord
    ) -> tuple[Path, bytes]:
        parser = configparser.ConfigParser(interpolation=None)
        parser["drive"] = {"identity": json.dumps(asdict(identity), sort_keys=True)}
        parser["gaps"] = {
            "method": record.settings.method.value,
            "accuracy": record.settings.accuracy.value,
            "preferred": record.preferred.value if record.preferred else "",
        }
        text = io.StringIO()
        parser.write(text)
        data = text.getvalue().encode("utf-8")
        if len(data) > 16384:
            raise ValueError("Drive gap settings exceed the size limit")
        return self._path(identity), data

    def save(self, identity: HardwareIdentity, record: GapRecord) -> None:
        path, data = self.prepare(identity, record)
        self.directory.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix=".gaps-", dir=self.directory)
        try:
            with os.fdopen(descriptor, "wb") as target:
                target.write(data)
                target.flush()
                os.fsync(target.fileno())
            os.replace(name, path)
        finally:
            if os.path.exists(name):
                os.unlink(name)
