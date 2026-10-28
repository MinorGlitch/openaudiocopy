"""Closed record codec for the private queue database; never imports stored types."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import fields, is_dataclass
from enum import Enum
from pathlib import Path
from typing import cast

from openaudiocopy.core.models.codec import CodecValidation, ValidationKind
from openaudiocopy.core.models.encoding import (
    AudioPicture,
    AudioTags,
    BitrateMode,
    FlacSettings,
    Mp3Settings,
    OutputPreset,
    WaveSettings,
)
from openaudiocopy.core.models.normalization import (
    NormalizationDecision,
    NormalizationGain,
)
from openaudiocopy.core.models.output import AlbumMetadata, CueIndex, CueSheet, CueTrack
from openaudiocopy.core.models.processing import ProcessingResult
from openaudiocopy.core.models.trimming import TrimResult
from openaudiocopy.core.pcm.checksums import PcmDigest

from .adapter import EncoderIdentity
from .model import AudioFileInput, EncodingRequest, OutputLocation, PcmArtifact

_RECORDS = {
    cls.__name__: cls
    for cls in (
        CodecValidation,
        AudioTags,
        AudioPicture,
        AudioFileInput,
        WaveSettings,
        FlacSettings,
        Mp3Settings,
        OutputPreset,
        NormalizationGain,
        AlbumMetadata,
        CueIndex,
        CueSheet,
        CueTrack,
        ProcessingResult,
        TrimResult,
        PcmDigest,
        EncoderIdentity,
        EncodingRequest,
        OutputLocation,
        PcmArtifact,
    )
}
_ENUMS = {
    cls.__name__: cls for cls in (BitrateMode, NormalizationDecision, ValidationKind)
}


def encode(value: object, save_asset: Callable[[str, bytes], None]) -> str:
    def record(item: object) -> object:
        if isinstance(item, bytes):
            key = hashlib.sha256(item).hexdigest()
            save_asset(key, item)
            return {"asset": key}
        if isinstance(item, Path):
            return {"path": str(item.absolute())}
        if isinstance(item, Enum):
            return {"enum": type(item).__name__, "value": item.value}
        if is_dataclass(item) and not isinstance(item, type):
            name = type(item).__name__
            if name not in _RECORDS:
                raise ValueError(f"Unsupported queue record: {name}")
            return {
                "record": name,
                "fields": {
                    field.name: record(getattr(item, field.name))
                    for field in fields(item)
                },
            }
        if isinstance(item, tuple):
            return [record(value) for value in item]
        if item is None or type(item) in (str, int, bool, float):
            return item
        raise ValueError(f"Unsupported queue value: {type(item).__name__}")

    return json.dumps(record(value), ensure_ascii=False)


def decode[T](text: str, expected: type[T], load_asset: Callable[[str], bytes]) -> T:
    def restore(item: object) -> object:
        if isinstance(item, list):
            return tuple(restore(value) for value in item)
        if not isinstance(item, dict):
            return item
        if set(item) == {"asset"}:
            return load_asset(item["asset"])
        if set(item) == {"path"}:
            return Path(item["path"])
        if set(item) == {"enum", "value"}:
            return _ENUMS[item["enum"]](item["value"])
        if set(item) == {"record", "fields"}:
            cls = cast(Callable[..., object], _RECORDS[item["record"]])
            return cls(**{key: restore(value) for key, value in item["fields"].items()})
        raise ValueError("Invalid queue record")

    try:
        value = restore(json.loads(text))
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("Invalid saved encoding request") from error
    if not isinstance(value, expected):
        raise ValueError("Unexpected saved encoding record")
    return value
