"""Independent scalar expectations and real addressed-drive calibration."""

import hashlib
import random
import struct
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.application.calibration import measure_offset
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SectorAddress,
)
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.core.verification.accuraterip.offset import (
    CalibrationResult,
    TrackOffsetCandidates,
    candidates,
    consistent_offsets,
    track_candidates,
)
from openaudiocopy.core.verification.accuraterip.records import parse_database
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.offsets.model import (
    DriveOffset,
    OffsetOrigin,
    add_calibration,
)
from openaudiocopy.devices.offsets.store import OffsetStore, decode, encode
from openaudiocopy.devices.virtual import VirtualDrive

IDENTITY = HardwareIdentity("ACME - CDROM", "1.0", "test", "test-bus")


def scalar(words: tuple[int, ...] | list[int]) -> int:
    return sum((index + 1) * value for index, value in enumerate(words)) & 0xFFFFFFFF


@pytest.mark.parametrize("offset", [-1763, -589, -1, 0, 1, 589, 1763])
def test_rolling_search_matches_independent_scalar(offset: int) -> None:
    rng = random.Random(73)
    words = [rng.getrandbits(32) for _ in range(588 + 2 * 1763)]
    crc = scalar(words[1763 + offset : 1763 + offset + 588])
    pcm = struct.pack(f"<{len(words)}I", *words)
    assert candidates(pcm, frozenset((crc,)), CancellationToken()) == (offset,)


def test_silence_zero_and_periodic_ambiguity() -> None:
    assert (
        candidates(bytes((588 + 3526) * 4), frozenset((0,)), CancellationToken()) == ()
    )
    pcm = struct.pack("<I", 1) * (588 + 3526)
    found = candidates(pcm, frozenset((scalar([1] * 588),)), CancellationToken())
    assert len(found) == 3527
    # A repeating window matches its record everywhere and identifies nothing.
    assert (
        track_candidates(pcm, frozenset((scalar([1] * 588),)), CancellationToken())
        == ()
    )
    assert consistent_offsets((TrackOffsetCandidates(1, (6,)),) * 6) == ()
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        candidates(pcm, frozenset((1,)), cancel)


class Pattern:
    def __init__(self, correction: int) -> None:
        self.correction = correction

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        return b"".join(
            struct.pack("<I", ((i * 2654435761) ^ (i >> 7)) & 0xFFFFFFFF)
            for i in range(start - self.correction, start - self.correction + count)
        )


@pytest.mark.parametrize(
    ("offset", "confidence"), [(-1763, 9), (-6, 9), (0, 9), (667, 0), (1763, 9)]
)
def test_calibration_through_virtual_drive(offset: int, confidence: int) -> None:
    """Records take part whatever their confidence, as in EAC."""
    layout = DiscLayout(
        "disc",
        tuple(
            DiscTrack(i + 1, SectorAddress(i * 500), SectorAddress((i + 1) * 500))
            for i in range(6)
        ),
        SectorAddress(3000),
    )
    identity = disc_id(layout)
    data = struct.pack(
        "<BIII", identity.tracks, identity.id1, identity.id2, identity.cddb
    )
    for track in layout.tracks:
        pcm = Pattern(0).read(
            SampleFramePosition((track.start + 450) * 588), SampleFrameCount(588)
        )
        data += struct.pack(
            "<BII",
            confidence,
            0x1234,
            scalar(tuple(x[0] for x in struct.iter_unpack("<I", pcm))),
        )
    database = parse_database(data, identity)
    drive = VirtualDrive(layout, Pattern(offset))
    result = measure_offset(drive, database, CancellationToken())
    assert result.offsets == (offset,)
    assert len(result.tracks) == 6
    with pytest.raises(ValueError, match="another disc"):
        measure_offset(
            drive,
            replace(database, disc=replace(identity, id1=identity.id1 + 1)),
            CancellationToken(),
        )


def calibration_result(disc: int, *offsets: int) -> CalibrationResult:
    """A disc whose six tracks each match at `offsets`, one per pressing."""
    return CalibrationResult(
        f"dBAR-006-{disc:08x}-00000001-00000002.bin",
        hashlib.sha256(str(disc).encode()).hexdigest(),
        "a" * 64,
        tuple(TrackOffsetCandidates(i, offsets or (6,)) for i in range(1, 7)),
    )


def test_calibration_requires_distinct_discs_and_preserves_conflicts(
    tmp_path: Path,
) -> None:
    record = DriveOffset(IDENTITY)
    record = add_calibration(record, calibration_result(1))
    record = add_calibration(record, calibration_result(1))
    assert len(record.calibrations) == 1 and record.frames is None
    record = add_calibration(record, calibration_result(2))
    record = add_calibration(record, calibration_result(3))
    assert record.origin == OffsetOrigin.CALIBRATED and record.frames == 6
    with pytest.raises(ValueError, match="disagrees"):
        add_calibration(record, calibration_result(4, 12))
    store = OffsetStore(tmp_path)
    store.save(record)
    assert store.load(IDENTITY) == record
    assert store.load(replace(IDENTITY, firmware="2.0")) is None
    assert decode(encode(record)) == record
    with pytest.raises(ValueError):
        decode(encode(record).replace(b"version = 1", b"version = 9"))
    with pytest.raises(ValueError):
        decode(encode(record) + b"\n[unknown]\na = 1\n")
    with pytest.raises(ValueError):
        decode(encode(record).replace(b"frames = 6", b"frames = true"))


def test_published_offset_is_confirmed_by_one_disc_that_includes_it() -> None:
    record = DriveOffset(IDENTITY, 6, OffsetOrigin.PUBLISHED, 6, "b" * 64)
    assert (
        add_calibration(record, calibration_result(1)).origin == OffsetOrigin.CALIBRATED
    )
    # A disc pressed several times matches once for each pressing; the
    # published correction is confirmed when it is one of them.
    pressed = add_calibration(record, calibration_result(1, -658, -6, 6, 12))
    assert pressed.origin == OffsetOrigin.CALIBRATED and pressed.frames == 6
    assert pressed.calibrations[0].offsets == (-658, -6, 6, 12)
    with pytest.raises(ValueError, match="published"):
        add_calibration(record, calibration_result(2, -658, 12))


def test_without_published_offset_three_discs_must_share_one() -> None:
    record = DriveOffset(IDENTITY)
    record = add_calibration(record, calibration_result(1, -658, -6, 6))
    record = add_calibration(record, calibration_result(2, -6, 6, 30))
    record = add_calibration(record, calibration_result(3, -6, 6))
    # Three discs, but two offsets still fit every one of them.
    assert record.origin == OffsetOrigin.UNCONFIGURED and record.frames is None
    record = add_calibration(record, calibration_result(4, 6, 100))
    assert record.origin == OffsetOrigin.CALIBRATED and record.frames == 6
    with pytest.raises(ValueError, match="disagree"):
        add_calibration(record, calibration_result(5, -6))


@pytest.mark.parametrize(
    ("confirmations", "refused"), [(7, True), (None, True), (6, False), (0, False)]
)
def test_only_a_well_confirmed_published_offset_refuses_a_disc(
    confirmations: int | None, refused: bool
) -> None:
    record = DriveOffset(
        IDENTITY,
        6,
        OffsetOrigin.PUBLISHED,
        6,
        "b" * 64,
        published_confirmations=confirmations,
    )
    if refused:
        with pytest.raises(ValueError, match="published"):
            add_calibration(record, calibration_result(1, 12))
        return

    # A correction few drives confirmed leaves the offset to three key discs.
    for disc in (1, 2, 3):
        record = add_calibration(record, calibration_result(disc, 12, 40 + disc))
    assert record.origin == OffsetOrigin.CALIBRATED and record.frames == 12
    assert record.published_frames == 6


def test_published_confirmations_are_saved_and_may_be_missing(tmp_path: Path) -> None:
    record = DriveOffset(
        IDENTITY, 6, OffsetOrigin.PUBLISHED, 6, "b" * 64, published_confirmations=200
    )
    assert decode(encode(record)) == record

    # A record saved before the number was kept reads as unknown.
    older = encode(record).replace(b"published_confirmations = 200\n", b"")
    assert decode(older) == replace(record, published_confirmations=None)
    assert decode(older).published_veto
