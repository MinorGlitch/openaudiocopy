"""Prove a bounded set of word corrections before changing any PCM."""

import zlib
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.core.verification.ctdb.crc import shift
from openaudiocopy.core.verification.ctdb.disc import MAX_OFFSET, STRIDE_FRAMES

from .decoder import decode
from .records import LANES, RecoveryRecord


@dataclass(frozen=True, slots=True)
class WordCorrection:
    # Absolute disc-relative 16-bit-word position. Two words form a stereo frame.
    word: int
    xor_value: int

    def __post_init__(self) -> None:
        if (
            type(self.word) is not int
            or type(self.xor_value) is not int
            or not 1 <= self.xor_value <= 0xFFFF
        ):
            raise ValueError(
                "Repair corrections require a word address and nonzero XOR"
            )


@dataclass(frozen=True, slots=True)
class RepairPlan:
    entry_id: int
    confidence: int
    offset_frames: int
    original_crc32: int
    repaired_crc32: int
    recovery_sha256: str
    corrections: tuple[WordCorrection, ...]


def corrected_crc(
    crc: int,
    changes: tuple[WordCorrection, ...],
    start_word: int,
    words: int,
    cancel: CancellationToken | None = None,
) -> int:
    token = cancel if cancel is not None else CancellationToken()
    delta, cursor = 0, start_word
    for index, change in enumerate(changes):
        if index % 128 == 0:
            token.check()
        if not cursor <= change.word < start_word + words:
            raise ValueError("CRC corrections must be ordered and inside the window")
        delta = shift(delta, (change.word - cursor) * 2)
        delta = zlib.crc32(change.xor_value.to_bytes(2, "little"), delta) ^ zlib.crc32(
            b"\0\0"
        )
        cursor = change.word + 1
    token.check()
    return crc ^ shift(delta, (start_word + words - cursor) * 2)


def candidate_offsets(
    audio: CTDBAccumulator, recovery: RecoveryRecord, cancel: CancellationToken
) -> tuple[int, ...]:
    count = len(recovery.planes)
    blocks = audio.disc.window_end // STRIDE_FRAMES - 1
    # The lookup signature covers only lane zero. It carries no alignment
    # information when that channel is silent. Fixed extra positions can also
    # land entirely in silence, so choose additional lanes from the full record.
    informative = [lane for lane in range(LANES) if any(recovery.column(lane))]
    selected = [0, 1]
    if informative:
        for index in (0, len(informative) // 2, len(informative) - 1):
            lane = informative[index]
            selected.extend((lane, lane ^ 1))
    probes = tuple((lane, recovery.column(lane)) for lane in dict.fromkeys(selected))
    anchor = informative[0] if informative else None
    anchor_reference = recovery.column(anchor) if anchor is not None else ()

    offsets = []
    for offset in range(-MAX_OFFSET, MAX_OFFSET + 1):
        if offset % 64 == 0:
            cancel.check()
        if not audio.complete(offset):
            continue
        # Use an informative lane as the alignment anchor.
        # Requiring spare capacity here rejects random full-degree locators
        # before polynomial factorization. Offset zero is the configured read
        # alignment and may use the decoder's full correction capacity.
        if offset != 0:
            if anchor is None:
                continue
            difference = tuple(
                left ^ right
                for left, right in zip(
                    audio.column(offset, anchor)[:count], anchor_reference, strict=True
                )
            )
            try:
                decode(difference, blocks, search_offset=True)
            except ValueError:
                continue
        try:
            for lane, reference in probes:
                difference = tuple(
                    left ^ right
                    for left, right in zip(
                        audio.column(offset, lane)[:count], reference, strict=True
                    )
                )
                decode(difference, blocks)
        except ValueError:
            continue
        offsets.append(offset)
        if len(offsets) > 64:
            raise ValueError(
                "CTDB offset search is inconclusive for this repetitive audio"
            )
    return tuple(offsets)


def plan_at_offset(
    audio: CTDBAccumulator,
    recovery: RecoveryRecord,
    offset: int,
    cancel: CancellationToken,
) -> RepairPlan:
    if recovery.entry.confidence <= 0:
        raise ValueError("Repair requires a positive-confidence database entry")
    if not audio.complete(offset):
        raise ValueError("Repair needs observed audio throughout its checksum window")
    blocks = audio.disc.window_end // STRIDE_FRAMES - 1
    start = (audio.disc.start_sector * 588 + STRIDE_FRAMES + offset) * 2
    changes = []
    count = len(recovery.planes)
    for lane in range(LANES):
        if lane % 64 == 0:
            cancel.check()
        difference = tuple(
            left ^ right
            for left, right in zip(
                audio.column(offset, lane)[:count], recovery.column(lane), strict=True
            )
        )
        for block, value in decode(difference, blocks):
            changes.append(
                WordCorrection(word=start + block * LANES + lane, xor_value=value)
            )
    ordered = tuple(sorted(changes, key=lambda change: change.word))
    crc = audio.crc(offset)
    repaired = corrected_crc(crc, ordered, start, blocks * LANES, cancel)
    if repaired != recovery.entry.crc32:
        raise ValueError("Recovered samples do not match the CTDB CRC")
    return RepairPlan(
        entry_id=recovery.entry.identifier,
        confidence=recovery.entry.confidence,
        offset_frames=offset,
        original_crc32=crc,
        repaired_crc32=repaired,
        recovery_sha256=recovery.source_sha256,
        corrections=ordered,
    )


def analyze(
    audio: CTDBAccumulator, recovery: RecoveryRecord, cancel: CancellationToken
) -> RepairPlan:
    plans = []
    for offset in candidate_offsets(audio, recovery, cancel):
        try:
            plan = plan_at_offset(audio, recovery, offset, cancel)
        except ValueError:
            continue
        if plans and plans[0].corrections != plan.corrections:
            raise ValueError("CTDB offsets produce conflicting repairs")
        plans.append(plan)
    if not plans:
        raise ValueError(
            "CTDB repair could not be established; "
            "damage or the comparison offset remains unresolved"
        )
    return min(plans, key=lambda plan: (abs(plan.offset_frames), plan.offset_frames))
