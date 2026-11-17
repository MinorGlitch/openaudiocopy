"""Independent edge probes for recovery windows and ambiguous signature lanes."""

import hashlib
import random
import struct
import zlib
from dataclasses import replace

import pytest
from fixtures.ctdb.repair.helpers import DISC, ORIGINAL, RECOVERY, recovery

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.models.units import SampleFramePosition
from openaudiocopy.core.repair.ctdb.analysis import (
    WordCorrection,
    analyze,
    corrected_crc,
    plan_at_offset,
)
from openaudiocopy.core.repair.ctdb.patch import AudioPatch
from openaudiocopy.core.repair.ctdb.records import LANES, parse_recovery
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator


def _accumulate(pcm: bytes) -> CTDBAccumulator:
    audio = CTDBAccumulator(DISC)
    for start in range(0, len(pcm), 613 * 4):
        audio.update(start // 4, pcm[start : start + 613 * 4], observed=True)
    return audio


@pytest.mark.parametrize("signal", ["silent-left", "short-bursts"])
def test_silent_probe_lanes_do_not_make_unique_repair_ambiguous(signal: str) -> None:
    # Keep fixed expected values for the retained word lanes. Replacing
    # every sample in a lane with zero also zeros its polynomial evaluations.
    clean = bytearray(ORIGINAL)
    record_bytes = bytearray(RECOVERY)

    def keep(lane: int) -> bool:
        if signal == "silent-left":
            return lane % 2 == 1
        return 1000 <= lane // 2 < 1500

    for word in range(len(clean) // 2):
        if not keep(word % LANES):
            clean[word * 2 : word * 2 + 2] = b"\0\0"
    for coefficient in range(16):
        first = coefficient * LANES * 2
        for lane in range(LANES):
            if not keep(lane):
                record_bytes[first + lane * 2 : first + lane * 2 + 2] = b"\0\0"
    entry = replace(
        recovery().entry,
        syndrome=(0,) * 16,
        crc32=zlib.crc32(clean[5880 * 4 : DISC.window_end * 4]),
    )
    record = parse_recovery(bytes(record_bytes), entry)
    damaged = bytearray(clean)
    damaged[18000 * 4 + 2] ^= 0x37
    audio = _accumulate(bytes(damaged))
    expected = bytes(clean)
    block = PcmBlock(SampleFramePosition(0), bytes(damaged), True)

    fixed_offset = plan_at_offset(audio, record, 0, CancellationToken())
    assert AudioPatch(fixed_offset).apply(block).pcm == expected
    discovered = analyze(audio, record, CancellationToken())
    assert discovered.offset_frames == 0
    assert AudioPatch(discovered).apply(block).pcm == expected


@pytest.mark.parametrize("offset", [-5879, -17, -1, 0, 1, 17, 5879])
def test_repair_comparison_offset_does_not_shift_output_audio(offset: int) -> None:
    if offset > 0:
        clean = bytes(offset * 4) + ORIGINAL[: -offset * 4]
    elif offset < 0:
        clean = ORIGINAL[-offset * 4 :] + bytes(-offset * 4)
    else:
        clean = ORIGINAL
    changed = bytearray(clean)
    words = (2 * (17000 + offset), 2 * (32000 + offset) + 1)
    for word, magnitude in zip(words, (0xFF19, 0x31F2), strict=True):
        struct.pack_into(
            "<H",
            changed,
            word * 2,
            struct.unpack_from("<H", changed, word * 2)[0] ^ magnitude,
        )
    source = bytes(changed)
    plan = analyze(_accumulate(source), recovery(), CancellationToken())
    assert plan.offset_frames == offset
    assert tuple(item.word for item in plan.corrections) == words
    patch = AudioPatch(plan)
    output = bytearray()
    for first in range(0, len(source), 397 * 4):
        output.extend(
            patch.apply(
                PcmBlock(
                    SampleFramePosition(first // 4),
                    source[first : first + 397 * 4],
                    True,
                )
            ).pcm
        )
    assert output == clean
    assert hashlib.sha256(source).digest() != hashlib.sha256(output).digest()


def test_crc_delta_matches_independent_full_byte_recalculation() -> None:
    rng = random.Random(6152837)
    for words in (1, 2, 11760, 100000):
        clean = rng.randbytes(words * 2)
        changed = bytearray(clean)
        positions = sorted({0, words - 1, *(rng.randrange(words) for _ in range(80))})
        absolute_start = 32001
        corrections = []
        for position in positions:
            magnitude = rng.randrange(1, 65536)
            value = int.from_bytes(changed[position * 2 : position * 2 + 2], "little")
            changed[position * 2 : position * 2 + 2] = (value ^ magnitude).to_bytes(
                2, "little"
            )
            corrections.append(WordCorrection(absolute_start + position, magnitude))
        assert corrected_crc(
            zlib.crc32(changed), tuple(corrections), absolute_start, words
        ) == zlib.crc32(clean)


def test_cancellation_between_syndrome_and_crc_validation_is_not_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fixtures.ctdb.repair.helpers import damage

    from openaudiocopy.core.control import JobCancelled

    audio = _accumulate(damage())
    cancel = CancellationToken()
    original_crc = audio.crc

    def cancelling_crc(offset: int) -> int:
        result = original_crc(offset)
        cancel.cancel()
        return result

    monkeypatch.setattr(audio, "crc", cancelling_crc)
    with pytest.raises(JobCancelled):
        plan_at_offset(audio, recovery(), 0, cancel)
