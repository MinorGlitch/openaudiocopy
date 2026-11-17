"""Bounded noise-profile files, with import of EAC's fixed raw .nrp layout."""

import json
import math
import os
import struct
import tempfile
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.filters import WINDOW, NoiseProfile
from openaudiocopy.persistence.documents import document_header, require_document

PROFILE_EXTENSION = ".oacnoise"
MAX_PROFILE_BYTES = 256 * 1024
EAC_PROFILE_BYTES = 0x20000
SCALE = "normalized-pcm-magnitude"
FIELDS = frozenset(
    (
        "sample_rate",
        "window_frames",
        "window",
        "scale",
        "left",
        "right",
    )
)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError(f"Duplicate noise-profile field: {name}")
        result[name] = value
    return result


def _nonfinite(value: str) -> object:
    raise ValueError(f"Noise-profile numbers must be finite: {value}")


def _channel(value: object) -> tuple[float, ...]:
    if not isinstance(value, list) or len(value) != WINDOW // 2 + 1:
        raise ValueError("The noise profile has the wrong number of bins")
    for magnitude in value:
        # Check the range before floating conversion: an untrusted JSON integer
        # can exceed what math.isfinite() can convert to a Python float.
        if type(magnitude) not in (int, float) or not 0 <= magnitude <= WINDOW:
            raise ValueError("Noise-profile magnitudes must be finite and valid")
    return tuple(float(magnitude) for magnitude in value)


def decode_profile(data: bytes) -> NoiseProfile:
    if len(data) > MAX_PROFILE_BYTES:
        raise ValueError("Noise profile exceeds the size limit")
    try:
        payload = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_unique_fields,
            parse_constant=_nonfinite,
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("Invalid noise-profile file") from error

    require_document(payload, "noise-profile", fields=set(FIELDS))
    if payload["scale"] != SCALE:
        raise ValueError("Unsupported noise-profile scale")
    if (
        type(payload["sample_rate"]) is not int
        or type(payload["window_frames"]) is not int
        or not isinstance(payload["window"], str)
    ):
        raise ValueError("Invalid noise-profile audio settings")
    return NoiseProfile(
        left=_channel(payload["left"]),
        right=_channel(payload["right"]),
        sample_rate=payload["sample_rate"],
        window_frames=payload["window_frames"],
        window=payload["window"],
    )


def decode_eac_profile(data: bytes) -> NoiseProfile:
    if len(data) != EAC_PROFILE_BYTES:
        raise ValueError("An EAC noise profile must contain exactly 131072 bytes")

    channels = []
    for offset in (0, 0x10000):
        spectrum = struct.unpack_from(f"<{WINDOW}d", data, offset)
        if any(
            not math.isfinite(value) or not 0 <= value <= WINDOW for value in spectrum
        ):
            raise ValueError("The EAC noise profile contains invalid magnitudes")
        # EAC stores the full real-input spectrum and an unused allocation tail.
        # Our real FFT needs only DC through Nyquist. Both use PCM / 32768 units.
        channels.append(spectrum[: WINDOW // 2 + 1])

    return NoiseProfile(left=channels[0], right=channels[1])


def encode_profile(profile: NoiseProfile) -> bytes:
    if not isinstance(profile, NoiseProfile):
        raise ValueError("Choose a valid noise profile")
    if type(profile.sample_rate) is not int or type(profile.window_frames) is not int:
        raise ValueError("Invalid noise-profile audio settings")

    payload = {
        **document_header("noise-profile"),
        "sample_rate": profile.sample_rate,
        "window_frames": profile.window_frames,
        "window": profile.window,
        "scale": SCALE,
        "left": profile.left,
        "right": profile.right,
    }
    return (
        json.dumps(payload, ensure_ascii=True, allow_nan=False, indent=2) + "\n"
    ).encode("utf-8")


def load_noise_profile(path: Path, cancel: CancellationToken) -> NoiseProfile:
    cancel.check()
    with path.open("rb") as stream:
        data = stream.read(MAX_PROFILE_BYTES + 1)
    cancel.check()
    if len(data) > MAX_PROFILE_BYTES:
        raise ValueError("Noise profile exceeds the size limit")

    if path.suffix.lower() == ".nrp":
        result = decode_eac_profile(data)
    else:
        result = decode_profile(data)
    cancel.check()
    return result


def save_noise_profile(
    profile: NoiseProfile, path: Path, cancel: CancellationToken
) -> None:
    cancel.check()
    if path.suffix.lower() == ".nrp":
        raise ValueError("Save native noise profiles with the .oacnoise extension")
    data = encode_profile(profile)
    cancel.check()
    descriptor, filename = tempfile.mkstemp(prefix=".oac-noise-", dir=path.parent)
    temporary = Path(filename)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        cancel.check()
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
