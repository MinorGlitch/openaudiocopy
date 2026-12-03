"""Frozen authored disc information, with faults applied only at the device edge."""

import json
from importlib.resources import files

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from .catalog import Album, Scenario


def _check(scenario: Scenario) -> None:
    if scenario == Scenario.METADATA_UNSUPPORTED:
        raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Disc metadata is unsupported")
    if scenario == Scenario.METADATA_READ_ERROR:
        raise DeviceError(
            DeviceErrorCode.READ_FAILED, "Could not read disc information"
        )


def cd_text(album: Album, scenario: Scenario) -> bytes:
    _check(scenario)
    if scenario == Scenario.NO_DISC_METADATA:
        return b"\0\x02\0\0"
    suffix = (
        "cdtext-languages.bin"
        if scenario == Scenario.MULTILINGUAL_CD_TEXT
        else "cdtext.bin"
    )
    if album.offset_test_shift is not None:
        return b""
    data = (
        files("openaudiocopy.demo")
        .joinpath("data", f"{album.key}.{suffix}")
        .read_bytes()
    )
    if scenario == Scenario.INVALID_CD_TEXT:
        damaged = bytearray(data)
        damaged[8] ^= 1
        return bytes(damaged)
    return data


def identifier(album: Album, scenario: Scenario, track: int = 0) -> str | None:
    _check(scenario)
    if scenario == Scenario.NO_DISC_METADATA or album.offset_test_shift is not None:
        return None
    resource = files("openaudiocopy.demo").joinpath("data", f"{album.key}.codes.json")
    values = json.loads(resource.read_text(encoding="utf-8"))
    if scenario == Scenario.CONFLICTING_CODES:
        return "5901234123464" if track == 0 else f"GBXYZ26{track:05d}"
    return values["catalog"] if track == 0 else values["isrcs"].get(str(track))
