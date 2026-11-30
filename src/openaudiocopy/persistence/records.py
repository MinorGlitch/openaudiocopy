"""A closed JSON codec: stored names never cause imports or code execution."""

import base64
import hashlib
import json
from collections.abc import Callable
from dataclasses import fields, is_dataclass
from enum import Enum
from functools import lru_cache
from pathlib import Path
from types import UnionType
from typing import Union, get_args, get_origin, get_type_hints


def require_record_fields(cls: type, values: object) -> None:
    """Saved records must contain the complete current dataclass schema."""
    if not isinstance(values, dict) or set(values) != {
        field.name for field in fields(cls) if field.init
    }:
        raise ValueError(f"Saved {cls.__name__} does not match the current schema")


@lru_cache(maxsize=4)
def _asset_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _type_shape(annotation: object) -> str:
    """Name a field's type the same way on every run."""
    arguments = get_args(annotation)
    if not arguments:
        name = getattr(annotation, "__qualname__", None)
        if name is None:
            return repr(annotation)
        return f"{getattr(annotation, '__module__', '')}.{name}"

    origin = get_origin(annotation)
    container = "union" if origin in (Union, UnionType) else _type_shape(origin)
    return f"{container}[{', '.join(map(_type_shape, arguments))}]"


class RecordCodec:
    def __init__(self, *roots: type) -> None:
        self.types: dict[str, type] = {}
        for root in roots:
            self._include(root)
        # Identifies the format of everything this codec writes. A record
        # stored under another fingerprint was written by different classes.
        self.fingerprint = self._fingerprint()

    def _fingerprint(self) -> str:
        """Hash the fields and types of every record class, and enum values."""
        shapes: dict[str, list[object]] = {}

        for name, cls in sorted(self.types.items()):
            if issubclass(cls, Enum):
                shapes[name] = [repr(member.value) for member in cls]
                continue
            hints = get_type_hints(cls)
            shapes[name] = [
                [field.name, _type_shape(hints[field.name])]
                for field in fields(cls)
                if field.init
            ]

        return hashlib.sha256(json.dumps(shapes).encode("utf-8")).hexdigest()

    def _include(self, cls: object) -> None:
        for argument in get_args(cls):
            self._include(argument)
        if not isinstance(cls, type):
            return
        if not (is_dataclass(cls) or issubclass(cls, Enum)):
            return
        name = cls.__module__ + "." + cls.__qualname__
        if name in self.types:
            return
        self.types[name] = cls
        if is_dataclass(cls):
            for annotation in get_type_hints(cls).values():
                self._include(annotation)

    def encode(
        self,
        value: object,
        save_asset: Callable[[str, bytes], None] | None = None,
    ) -> str:
        def visit(item: object) -> object:
            if isinstance(item, Enum):
                return {"enum": self._name(type(item)), "value": item.value}
            if isinstance(item, Path):
                return {"path": str(item.absolute())}
            if isinstance(item, bytes):
                if save_asset is not None:
                    digest = _asset_digest(item)
                    save_asset(digest, item)
                    return {"asset": digest}
                return {"bytes": base64.b64encode(item).decode("ascii")}
            if is_dataclass(item) and not isinstance(item, type):
                return {
                    "record": self._name(type(item)),
                    "fields": {
                        field.name: visit(getattr(item, field.name))
                        for field in fields(item)
                        if field.init
                    },
                }
            if isinstance(item, tuple):
                return [visit(part) for part in item]
            if item is None or type(item) in (str, int, float, bool):
                return item
            raise ValueError(f"Unsupported saved value: {type(item).__name__}")

        return json.dumps(visit(value), ensure_ascii=False, allow_nan=False)

    def _name(self, cls: type) -> str:
        name = cls.__module__ + "." + cls.__qualname__
        if name not in self.types:
            raise ValueError(f"Unsupported saved record: {name}")
        return name

    def decode[T](
        self,
        text: str,
        expected: type[T],
        load_asset: Callable[[str], bytes] | None = None,
    ) -> T:
        def visit(item: object) -> object:
            if isinstance(item, list):
                return tuple(visit(part) for part in item)
            if not isinstance(item, dict):
                return item
            if set(item) == {"enum", "value"}:
                return self.types[item["enum"]](item["value"])
            if set(item) == {"path"}:
                return Path(item["path"])
            if set(item) == {"bytes"}:
                return base64.b64decode(item["bytes"], validate=True)
            if set(item) == {"asset"} and load_asset is not None:
                data = load_asset(item["asset"])
                if hashlib.sha256(data).hexdigest() != item["asset"]:
                    raise ValueError("Saved artwork changed")
                return data
            if set(item) == {"record", "fields"}:
                cls = self.types[item["record"]]
                require_record_fields(cls, item["fields"])
                return cls(**{key: visit(part) for key, part in item["fields"].items()})
            raise ValueError("Invalid saved record")

        try:
            value = visit(json.loads(text))
        except (
            KeyError,
            TypeError,
            ValueError,
            AttributeError,
            RecursionError,
        ) as error:
            raise ValueError("Invalid saved record") from error
        if not isinstance(value, expected):
            raise ValueError("Unexpected saved record")
        return value
