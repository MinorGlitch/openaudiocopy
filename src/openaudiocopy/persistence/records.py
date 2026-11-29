"""A closed JSON codec: stored names never cause imports or code execution."""

import base64
import hashlib
import json
from collections.abc import Callable
from dataclasses import fields, is_dataclass
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import get_args, get_type_hints


def require_record_fields(cls: type, values: object) -> None:
    """Saved records must contain the complete current dataclass schema."""
    if not isinstance(values, dict) or set(values) != {
        field.name for field in fields(cls) if field.init
    }:
        raise ValueError(f"Saved {cls.__name__} does not match the current schema")


@lru_cache(maxsize=4)
def _asset_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class RecordCodec:
    def __init__(self, *roots: type) -> None:
        self.types: dict[str, type] = {}
        for root in roots:
            self._include(root)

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
        save_records: Callable[[tuple[object, ...]], str | None] | None = None,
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
                if save_records is not None:
                    digest = save_records(item)
                    if digest is not None:
                        return {"records": digest}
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
        *,
        shared_record_type: type | None = None,
    ) -> T:
        """Share verified references to a caller-specified immutable record type."""
        shared: dict[str, object] = {}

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
            if set(item) == {"records"} and load_asset is not None:
                digest = item["records"]
                if digest in shared:
                    return shared[digest]
                data = load_asset(digest)
                if hashlib.sha256(data).hexdigest() != digest:
                    raise ValueError("Saved records changed")
                value = visit(json.loads(data))
                if shared_record_type is not None and (
                    type(value) is shared_record_type
                    or (
                        isinstance(value, tuple)
                        and all(type(part) is shared_record_type for part in value)
                    )
                ):
                    shared[digest] = value
                return value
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
