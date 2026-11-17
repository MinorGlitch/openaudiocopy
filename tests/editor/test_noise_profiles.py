import json
import math
import os
import struct
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from openaudiocopy.application.editor import noise_profiles as profile_files
from openaudiocopy.application.editor.noise_profiles import (
    EAC_PROFILE_BYTES,
    MAX_PROFILE_BYTES,
    decode_eac_profile,
    decode_profile,
    encode_profile,
    load_noise_profile,
    save_noise_profile,
)
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.editor.filters import NoiseProfile, profile_noise

from .effect_helpers import MemoryAudio, region


def profile() -> NoiseProfile:
    return NoiseProfile(
        left=tuple(index / 8192 for index in range(2049)),
        right=tuple(index / 4096 for index in range(2049)),
    )


def legacy_profile() -> bytearray:
    data = bytearray(EAC_PROFILE_BYTES)
    for channel in range(2):
        spectrum = tuple((index + channel) / 16 for index in range(4096))
        struct.pack_into("<4096d", data, channel * 0x10000, *spectrum)
        # Allocation tails are not part of EAC's calculated spectrum.
        struct.pack_into(
            "<4096d", data, channel * 0x10000 + 0x8000, *([math.nan] * 4096)
        )
    return data


def test_captured_profile_round_trip_preserves_every_magnitude(tmp_path: Path) -> None:
    source = MemoryAudio(
        [
            (
                round(31 * math.sin(2 * math.pi * n / 71)),
                round(13 * math.cos(2 * math.pi * n / 43)),
            )
            for n in range(4352)
        ]
    )
    expected = profile_noise(source, region(0, source.frames), CancellationToken())
    destination = tmp_path / "quiet passage.oacnoise"
    save_noise_profile(expected, destination, CancellationToken())

    assert load_noise_profile(destination, CancellationToken()) == expected
    assert destination.stat().st_size < MAX_PROFILE_BYTES
    assert json.loads(destination.read_bytes())["scale"] == "normalized-pcm-magnitude"
    assert not list(tmp_path.glob(".oac-noise-*"))


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("format", "other"),
        ("version", 0),
        ("version", True),
        ("sample_rate", 48000),
        ("sample_rate", 44100.0),
        ("sample_rate", "44100"),
        ("window_frames", 2048),
        ("window_frames", 4096.0),
        ("window", "hann-periodic"),
        ("window", None),
        ("scale", "integer-pcm-magnitude"),
        ("left", [0.0] * 2048),
        ("right", [0.0] * 2050),
        ("left", None),
        ("right", {}),
        ("unsupported", 1),
    ),
)
def test_native_profile_rejects_incompatible_fields(field: str, value: object) -> None:
    payload = json.loads(encode_profile(profile()))
    payload[field] = value
    with pytest.raises(ValueError):
        decode_profile(json.dumps(payload).encode())


@pytest.mark.parametrize(
    "value",
    (-0.001, 4096.001, True, None, "1", [], math.nan, math.inf, -math.inf, 10**400),
)
def test_native_profile_rejects_invalid_bins_without_numeric_overflow(
    value: object,
) -> None:
    payload = json.loads(encode_profile(profile()))
    payload["right"][1024] = value
    with pytest.raises(ValueError):
        decode_profile(json.dumps(payload).encode())


@pytest.mark.parametrize(
    "data",
    (
        b"",
        b"\xff",
        b"null",
        b"[]",
        b'{"format": 1, "format": 2}',
        b"[" * 2000 + b"0" + b"]" * 2000,
        b" " * (MAX_PROFILE_BYTES + 1),
    ),
)
def test_native_profile_rejects_malformed_or_unbounded_input(data: bytes) -> None:
    with pytest.raises(ValueError):
        decode_profile(data)


def test_legacy_import_uses_dc_through_nyquist_and_ignores_unused_tail(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "captured.NRP"
    destination.write_bytes(legacy_profile())
    result = load_noise_profile(destination, CancellationToken())

    assert result.left == tuple(index / 16 for index in range(2049))
    assert result.right == tuple((index + 1) / 16 for index in range(2049))
    assert result.sample_rate == 44100
    assert result.window_frames == 4096
    assert result.window == "hann-symmetric"


@pytest.mark.parametrize("offset", (0, 2048 * 8, 4095 * 8, 0x10000, 0x10000 + 4095 * 8))
@pytest.mark.parametrize("value", (-1.0, math.nan, math.inf, 4097.0))
def test_legacy_import_validates_all_meaningful_spectrum_bins(
    offset: int, value: float
) -> None:
    data = legacy_profile()
    struct.pack_into("<d", data, offset, value)
    with pytest.raises(ValueError, match="magnitudes"):
        decode_eac_profile(bytes(data))


@pytest.mark.parametrize("difference", (-1, 1))
def test_legacy_profile_must_have_exact_allocation_length(difference: int) -> None:
    with pytest.raises(ValueError, match="exactly"):
        decode_eac_profile(bytes(EAC_PROFILE_BYTES + difference))


def test_native_save_does_not_mislabel_json_as_eac_profile(tmp_path: Path) -> None:
    destination = tmp_path / "saved.nrp"
    with pytest.raises(ValueError, match="extension"):
        save_noise_profile(profile(), destination, CancellationToken())
    assert not destination.exists()


def test_profile_save_rejects_metadata_that_could_not_be_reloaded() -> None:
    invalid = replace(profile(), sample_rate=44100.0)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="audio settings"):
        encode_profile(invalid)


def test_profile_load_and_save_cancel_before_opening_files(tmp_path: Path) -> None:
    token = CancellationToken()
    token.cancel()
    path = tmp_path / "missing.oacnoise"
    with pytest.raises(JobCancelled):
        load_noise_profile(path, token)
    with pytest.raises(JobCancelled):
        save_noise_profile(profile(), path, token)
    assert not list(tmp_path.iterdir())


def test_cancel_after_flush_preserves_previous_profile_and_removes_temporary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "saved.oacnoise"
    destination.write_bytes(b"previous profile")
    token = CancellationToken()

    def synced(descriptor: int) -> None:
        os.fsync(descriptor)
        token.cancel()

    monkeypatch.setattr(
        profile_files,
        "os",
        SimpleNamespace(fdopen=os.fdopen, fsync=synced, replace=os.replace),
    )
    with pytest.raises(JobCancelled):
        save_noise_profile(profile(), destination, token)

    assert destination.read_bytes() == b"previous profile"
    assert not list(tmp_path.glob(".oac-noise-*"))


def test_publication_failure_preserves_previous_profile_and_removes_temporary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "saved.oacnoise"
    destination.write_bytes(b"previous profile")

    def refuse(_source: Path, _destination: Path) -> None:
        raise PermissionError("Destination is locked")

    monkeypatch.setattr(
        profile_files,
        "os",
        SimpleNamespace(fdopen=os.fdopen, fsync=os.fsync, replace=refuse),
    )
    with pytest.raises(PermissionError, match="locked"):
        save_noise_profile(profile(), destination, CancellationToken())

    assert destination.read_bytes() == b"previous profile"
    assert not list(tmp_path.glob(".oac-noise-*"))


def test_profile_load_rejects_oversized_disk_file(tmp_path: Path) -> None:
    destination = tmp_path / "oversized.oacnoise"
    destination.write_bytes(b" " * (MAX_PROFILE_BYTES + 1))
    with pytest.raises(ValueError, match="size limit"):
        load_noise_profile(destination, CancellationToken())
