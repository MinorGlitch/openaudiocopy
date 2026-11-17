"""Validate a bounded set of word corrections before changing any PCM."""

import zlib
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.core.verification.ctdb.crc import shift
from openaudiocopy.core.verification.ctdb.disc import MAX_OFFSET, STRIDE_FRAMES

from .decoder import decode
from .erasures import ErasureHints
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
    audio: CTDBAccumulator,
    recovery: RecoveryRecord,
    cancel: CancellationToken,
    *,
    erasures: tuple[SampleRange, ...] = (),
    uncertain: tuple[SampleRange, ...] = (),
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
    anchors = tuple((lane, reference) for lane, reference in probes if any(reference))
    hint_sets = tuple(
        ErasureHints(ranges) for ranges in _hint_sets(erasures, uncertain)
    )

    offsets = []
    for offset in range(-MAX_OFFSET, MAX_OFFSET + 1):
        if offset % 64 == 0:
            cancel.check()
        if not audio.complete(offset):
            continue
        start_word = (audio.disc.start_sector * 588 + STRIDE_FRAMES + offset) * 2
        # An offset remains eligible if any complete hint set supports it.
        # A broad order dispute must not hide alignment found with precise
        # positioned-value hints. Full matrix and CRC validation follow later.
        for hints in hint_sets:
            if offset != 0:
                for lane, reference in anchors:
                    difference = tuple(
                        left ^ right
                        for left, right in zip(
                            audio.column(offset, lane)[:count], reference, strict=True
                        )
                    )
                    try:
                        _decode_lane(
                            difference,
                            blocks,
                            hints,
                            start_word,
                            lane,
                            search_offset=True,
                        )
                    except ValueError:
                        continue
                    break
                else:
                    continue
            try:
                for lane, reference in probes:
                    difference = tuple(
                        left ^ right
                        for left, right in zip(
                            audio.column(offset, lane)[:count], reference, strict=True
                        )
                    )
                    _decode_lane(difference, blocks, hints, start_word, lane)
            except ValueError:
                continue
            offsets.append(offset)
            break
        if len(offsets) > 64:
            raise ValueError(
                "CTDB offset search is inconclusive for this repetitive audio"
            )
    return tuple(offsets)


def _decode_lane(
    difference: tuple[int, ...],
    blocks: int,
    hints: ErasureHints,
    start_word: int,
    lane: int,
    *,
    search_offset: bool = False,
) -> tuple[tuple[int, int], ...]:
    if any(difference):
        positions = hints.column(start_word, lane, blocks, len(difference))
        if positions:
            try:
                return decode(
                    difference,
                    blocks,
                    search_offset=search_offset,
                    erasures=positions,
                )
            except ValueError:
                pass
    return decode(difference, blocks, search_offset=search_offset)


def plan_at_offset(
    audio: CTDBAccumulator,
    recovery: RecoveryRecord,
    offset: int,
    cancel: CancellationToken,
    *,
    erasures: tuple[SampleRange, ...] = (),
    uncertain: tuple[SampleRange, ...] = (),
) -> RepairPlan:
    failure = None
    for hints in _hint_sets(erasures, uncertain):
        try:
            return _plan_at_offset(audio, recovery, offset, cancel, hints)
        except ValueError as error:
            failure = error
    assert failure is not None
    raise failure


def _hint_sets(
    erasures: tuple[SampleRange, ...], uncertain: tuple[SampleRange, ...]
) -> tuple[tuple[SampleRange, ...], ...]:
    # Keep three complete, deterministic attempts. Broad uncertainty can add
    # false erasures and consume capacity needed for unknown errors, so it must
    # not replace precise positioned-value evidence. Never trim either set.
    return tuple(dict.fromkeys(((), erasures, (*erasures, *uncertain))))


def _plan_at_offset(
    audio: CTDBAccumulator,
    recovery: RecoveryRecord,
    offset: int,
    cancel: CancellationToken,
    erasures: tuple[SampleRange, ...],
) -> RepairPlan:
    if recovery.entry.confidence <= 0:
        raise ValueError("Repair requires a positive-confidence database entry")
    if not audio.complete(offset):
        raise ValueError("Repair needs observed audio throughout its checksum window")
    blocks = audio.disc.window_end // STRIDE_FRAMES - 1
    start = (audio.disc.start_sector * 588 + STRIDE_FRAMES + offset) * 2
    changes = []
    count = len(recovery.planes)
    hints = ErasureHints(erasures)
    for lane in range(LANES):
        if lane % 64 == 0:
            cancel.check()
        difference = tuple(
            left ^ right
            for left, right in zip(
                audio.column(offset, lane)[:count], recovery.column(lane), strict=True
            )
        )
        for block, value in _decode_lane(difference, blocks, hints, start, lane):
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
    audio: CTDBAccumulator,
    recovery: RecoveryRecord,
    cancel: CancellationToken,
    *,
    erasures: tuple[SampleRange, ...] = (),
    uncertain: tuple[SampleRange, ...] = (),
) -> RepairPlan:
    plans = []
    for offset in candidate_offsets(
        audio, recovery, cancel, erasures=erasures, uncertain=uncertain
    ):
        try:
            plan = plan_at_offset(
                audio, recovery, offset, cancel, erasures=erasures, uncertain=uncertain
            )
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
