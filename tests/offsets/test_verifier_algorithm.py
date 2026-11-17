"""Independent verifier regressions for calibration results and saved corrections."""

import hashlib
import random
import struct
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.verification.accuraterip.offset import (
    CalibrationResult,
    TrackOffsetCandidates,
    candidates,
)
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.offsets.model import (
    DriveOffset,
    OffsetOrigin,
    add_calibration,
)
from openaudiocopy.devices.offsets.store import OffsetStore, encode

IDENTITY = HardwareIdentity("unit-1", "ACME CDROM", "1.2", "test", "test-os")


def observation(identity: int, offset: int = -6) -> CalibrationResult:
    return CalibrationResult(
        disc_id=f"dBAR-006-{identity:08x}-00000001-00000002.bin",
        toc_hash=hashlib.sha256(str(identity).encode()).hexdigest(),
        source_sha256="a" * 64,
        tracks=tuple(TrackOffsetCandidates(i, (offset,)) for i in range(1, 7)),
    )


def test_every_search_position_agrees_with_literal_weighted_sum() -> None:
    rng = random.Random(763)
    words = [rng.getrandbits(32) for _ in range(588 + 2 * 1763)]
    checksums = [
        sum(
            weight * value for weight, value in enumerate(words[start : start + 588], 1)
        )
        & 0xFFFFFFFF
        for start in range(3527)
    ]
    selected = frozenset(checksums[::43]) | {0}
    expected = tuple(
        index - 1763
        for index, checksum in enumerate(checksums)
        if checksum and checksum in selected
    )
    pcm = struct.pack(f"<{len(words)}I", *words)

    assert candidates(pcm, selected, CancellationToken()) == expected


@pytest.mark.parametrize("same_field", ["toc_hash", "disc_id"])
def test_changed_response_cannot_count_same_disc_again(same_field: str) -> None:
    first = observation(1)
    second = replace(
        observation(2),
        **{same_field: getattr(first, same_field)},
    )
    record = add_calibration(DriveOffset(IDENTITY), first)
    record = add_calibration(record, second)
    record = add_calibration(record, observation(3))

    assert len(record.calibrations) == 2
    assert record.frames is None
    assert record.origin == OffsetOrigin.UNCONFIGURED


@pytest.mark.parametrize("offset", [-12, 0, 6])
def test_conflicting_reobservation_keeps_prior_results(offset: int) -> None:
    original = add_calibration(DriveOffset(IDENTITY), observation(1))
    with pytest.raises(ValueError, match="disagree"):
        add_calibration(original, observation(1, offset))

    assert original.calibrations[0].frames == -6
    assert original.frames is None


def test_failed_atomic_save_preserves_old_offset_and_cleans_temporary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = OffsetStore(tmp_path / "offsets")
    original = DriveOffset(IDENTITY, -6, OffsetOrigin.MANUAL)
    store.save(original)

    def fail_replace(source: str, destination: Path) -> None:
        raise OSError("publication failed")

    monkeypatch.setattr("openaudiocopy.devices.offsets.store.os.replace", fail_replace)
    with pytest.raises(OSError, match="publication failed"):
        store.save(replace(original, frames=12))

    assert store.load(IDENTITY) == original
    assert list(store.directory.iterdir()) == [store.path(IDENTITY)]


def test_misfiled_record_is_rejected_and_identity_changes_do_not_reuse_offset(
    tmp_path: Path,
) -> None:
    store = OffsetStore(tmp_path)
    original = DriveOffset(IDENTITY, -6, OffsetOrigin.MANUAL)
    store.save(original)
    for field in ("device_id", "model", "firmware", "transport", "environment"):
        changed = replace(IDENTITY, **{field: getattr(IDENTITY, field) + "-changed"})
        assert store.load(changed) is None

    impostor = replace(original, identity=replace(IDENTITY, firmware="2.0"))
    store.path(IDENTITY).write_bytes(encode(impostor))
    with pytest.raises(ValueError, match="another drive or firmware"):
        store.load(IDENTITY)
