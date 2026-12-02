"""Choose one block of audio from repeated reads of the same sectors.

The procedure follows Exact Audio Copy's reread recovery. Reads that differ
grossly from the others leave the vote. A stereo frame is confirmed when one
value has a clear majority. Every other frame is assembled byte by byte, then
bit by bit, and reported as suspicious.

A majority that needs reads the drive flagged with C2 keeps its value but is
not confirmed, which is stricter than Exact Audio Copy: a drive that conceals
an uncorrectable frame can return the same interpolated value on most reads.
"""

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

FRAME_BYTES = 4

# Fewer reads than this cannot confirm a value, and flagged or outlying reads
# only leave the vote while this many others remain.
MINIMUM_VOTERS = 6

# Two reads of the same audio differ in fewer than one byte in 44, half a
# sector in a 22-sector block. More than that is audio from another position.
NEAR_MATCH_DIVISOR = 44

type Rows = NDArray[np.uint8] | NDArray[np.uint32]
type Mask = NDArray[np.bool_]


@dataclass(frozen=True, slots=True)
class SelectedAudio:
    pcm: bytes
    # One byte per stereo frame, nonzero where no value was confirmed.
    suspicious: bytes

    @property
    def confirmed(self) -> bool:
        return not any(self.suspicious)


def select_audio(
    reads: Sequence[bytes], c2_masks: Sequence[bytes | None]
) -> SelectedAudio:
    """Vote among independent reads of one block.

    Each mask holds one value per stereo frame, nonzero where the drive flagged
    that frame. A flagged read still votes when too few unflagged reads remain,
    but a value it supports is confirmed only if the unflagged reads alone
    would confirm it.
    """
    if not reads or len(reads) != len(c2_masks):
        raise ValueError("Voting needs one C2 mask entry per read")

    size = len(reads[0])
    frame_count = size // FRAME_BYTES
    if not size or size % FRAME_BYTES or any(len(read) != size for read in reads):
        raise ValueError("Voting needs equal reads of whole stereo frames")
    if any(mask is not None and len(mask) != frame_count for mask in c2_masks):
        raise ValueError("A C2 mask needs one value per stereo frame")

    octets = np.stack([np.frombuffer(read, dtype=np.uint8) for read in reads])
    frames = octets.view("<u4")
    voters, flagged = _frame_voters(octets, c2_masks)

    value, support = _most_supported(frames, voters)
    voter_count = voters.sum(axis=0)
    majority = (voter_count >= MINIMUM_VOTERS) & (support >= _majority(voter_count))

    # A frame with a majority keeps that value, even when it is not confirmed.
    selected = value.astype("<u4")
    open_frames = np.flatnonzero(~majority)
    if open_frames.size:
        columns = (open_frames[:, None] * FRAME_BYTES + np.arange(FRAME_BYTES)).ravel()
        chosen = _vote_octets(
            octets[:, columns],
            np.repeat(voters[:, open_frames], FRAME_BYTES, axis=1),
        )
        selected.view(np.uint8)[columns] = chosen

    confirmed = majority & ~_needs_flagged_reads(frames, value, voters, flagged)
    return SelectedAudio(
        pcm=selected.tobytes(),
        suspicious=(~confirmed).astype(np.uint8).tobytes(),
    )


def _majority(voter_count: NDArray[np.intp]) -> NDArray[np.intp]:
    # A value needs more than half of the voters besides one that returned it:
    # 10 of 16, as in the reference procedure.
    return voter_count // 2 + 2


def _frame_voters(
    octets: NDArray[np.uint8], c2_masks: Sequence[bytes | None]
) -> tuple[Mask, Mask]:
    """Mark which reads vote on each stereo frame, and which the drive flagged."""
    read_count, size = octets.shape
    frame_count = size // FRAME_BYTES

    group = _near_match_group(octets)
    if group.sum() < max(MINIMUM_VOTERS, read_count // 2 + 1):
        # Without a group holding most of the reads, none of them is an outlier.
        group = np.ones(read_count, dtype=np.bool_)
    voters = np.repeat(group[:, None], frame_count, axis=1)

    flagged = np.zeros((read_count, frame_count), dtype=np.bool_)
    for index, mask in enumerate(c2_masks):
        if mask is not None:
            flagged[index] = np.frombuffer(mask, dtype=np.uint8) != 0

    unflagged = voters & ~flagged
    enough = unflagged.sum(axis=0) >= MINIMUM_VOTERS
    return np.where(enough[None, :], unflagged, voters), flagged


def _needs_flagged_reads(
    frames: Rows, value: Rows, voters: Mask, flagged: Mask
) -> Mask:
    """Mark the frames whose majority value rests on reads flagged with C2.

    That is a value that flagged voters return, and that the unflagged voters
    alone would not confirm.
    """
    returned = (frames == value) & voters
    flagged_support = (returned & flagged).sum(axis=0)

    unflagged_count = (voters & ~flagged).sum(axis=0)
    unflagged_support = (returned & ~flagged).sum(axis=0)
    unflagged_majority = (unflagged_count >= MINIMUM_VOTERS) & (
        unflagged_support >= _majority(unflagged_count)
    )
    return (flagged_support > 0) & ~unflagged_majority


def _near_match_group(octets: NDArray[np.uint8]) -> Mask:
    """Find the reads that agree closely with one reference read."""
    read_count, size = octets.shape

    near = np.ones((read_count, read_count), dtype=np.bool_)
    for first in range(read_count):
        for second in range(first + 1, read_count):
            mismatches = int(np.count_nonzero(octets[first] != octets[second]))
            close = mismatches * NEAR_MATCH_DIVISOR < size
            near[first, second] = close
            near[second, first] = close

    others = near.sum(axis=1) - 1
    reference = int(others.argmax())
    for candidate in range(read_count):
        if others[candidate] > read_count // 2:
            reference = candidate
            break

    return near[reference]


def _most_supported(values: Rows, voters: Mask) -> tuple[Rows, NDArray[np.intp]]:
    """Return, per column, the voted value held by the most voters."""
    best_value = values[0].copy()
    best_support = np.zeros(values.shape[1], dtype=np.intp)

    for row, voting in zip(values, voters, strict=True):
        support = ((values == row) & voters).sum(axis=0)
        better = voting & (support > best_support)
        best_value[better] = row[better]
        best_support[better] = support[better]

    return best_value, best_support


def _vote_octets(octets: NDArray[np.uint8], voters: Mask) -> NDArray[np.uint8]:
    """Choose each byte by majority, and bytes without one bit by bit."""
    value, support = _most_supported(octets, voters)
    voter_count = voters.sum(axis=0)
    chosen = value.astype(np.uint8)

    split = np.flatnonzero(support < _majority(voter_count))
    if split.size:
        candidates = octets[:, split]
        voting = voters[:, split]
        # A set bit wins an even split, as in the reference procedure.
        needed = (voter_count[split] - 1) // 2

        voted = np.zeros(split.size, dtype=np.uint8)
        for bit in range(8):
            ones = (((candidates >> bit) & 1).astype(np.bool_) & voting).sum(axis=0)
            voted |= (ones > needed).astype(np.uint8) << bit
        chosen[split] = voted

    return chosen
