"""Portable repair checked against fixed full matrices and exact source PCM."""

import hashlib
import random
import struct
from dataclasses import replace

import pytest
from fixtures.ctdb.repair.helpers import (
    CHECKS,
    DISC,
    ORIGINAL,
    RECOVERY,
    damage,
    recovery,
)

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.models.units import SampleFramePosition
from openaudiocopy.core.repair.ctdb.analysis import analyze, plan_at_offset
from openaudiocopy.core.repair.ctdb.decoder import decode
from openaudiocopy.core.repair.ctdb.field import multiply, power
from openaudiocopy.core.repair.ctdb.patch import AudioPatch
from openaudiocopy.core.repair.ctdb.records import LANES, parse_recovery
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator


def accumulator(data: bytes, *, observed: bool = True) -> CTDBAccumulator:
    audio = CTDBAccumulator(DISC)
    for byte in range(0, len(data), 997 * 4):
        audio.update(byte // 4, data[byte : byte + 997 * 4], observed=observed)
    return audio


def test_every_shifted_lane_matches_original_matrix() -> None:
    audio = accumulator(ORIGINAL)
    for row in CHECKS:
        columns = tuple(audio.column(row["offset"], lane) for lane in range(LANES))
        blob = b"".join(
            struct.pack("<11760H", *(col[j] for col in columns)) for j in range(16)
        )
        assert hashlib.sha256(blob).hexdigest() == row["recovery_sha256"]
        assert audio.crc(row["offset"]) == int(row["crc32"], 16)


@pytest.mark.parametrize(
    "words",
    [
        (13000, 24001, 59000, 59997, 99998),
        tuple(11760 + i * 11760 for i in range(8)),
        tuple(range(23999, 25999)),
    ],
)
def test_exact_repair_at_capacity_and_across_channels(words: tuple[int, ...]) -> None:
    source = damage(words)
    plan = analyze(accumulator(source), recovery(), CancellationToken())
    assert {item.word for item in plan.corrections} == set(words)
    repaired = AudioPatch(plan).apply(PcmBlock(SampleFramePosition(0), source, True))
    assert repaired.pcm == ORIGINAL
    assert source == damage(words)


def test_repair_rejects_excess_errors_missing_samples_and_wrong_crc() -> None:
    audio = accumulator(damage(tuple(11760 + i * 11760 for i in range(9))))
    with pytest.raises(ValueError):
        plan_at_offset(audio, recovery(), 0, CancellationToken())
    with pytest.raises(ValueError, match="observed"):
        plan_at_offset(
            accumulator(damage(), observed=False), recovery(), 0, CancellationToken()
        )
    record = recovery()
    with pytest.raises(ValueError, match="CRC"):
        plan_at_offset(
            accumulator(damage()),
            replace(record, entry=replace(record.entry, crc32=1)),
            0,
            CancellationToken(),
        )


@pytest.mark.parametrize(
    "payload", [b"", RECOVERY[:-1], RECOVERY + b"\0\0", b"\0" * len(RECOVERY)]
)
def test_record_length_and_lookup_signature_are_required(payload: bytes) -> None:
    with pytest.raises(ValueError):
        parse_recovery(payload, recovery().entry)


def test_cancelled_repair_does_not_analyze() -> None:
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        analyze(accumulator(damage()), recovery(), cancel)


def test_field_decoder_against_independent_error_polynomial() -> None:
    rng = random.Random(9071)
    for blocks in (11, 36000):
        for count in range(1, 9):
            errors = sorted(
                (block, rng.randrange(1, 65536))
                for block in rng.sample(range(blocks), count)
            )
            syndromes = []
            for j in range(16):
                value = 0
                for block, magnitude in errors:
                    value ^= multiply(magnitude, power((blocks - 1 - block) * j))
                syndromes.append(value)
            assert decode(tuple(syndromes), blocks) == tuple(errors)
