"""Examine C2 Feature: look for C2 error reports on a damaged CD, as EAC does.

Detect Read Features only shows that the drive returns C2 pointers. This scan
reads the audio with them until it finds a place where they mark an error, and
reads that place again after reading elsewhere. A drive that reports real
errors marks them differently on the second read; pointers that stay the same
in place after place are taken to mark something other than errors.
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

import numpy as np

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadSession
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from ..drive import HardwareDrive

# EAC reads the audio in groups of this many sectors.
GROUP_SECTORS = 24
# Groups read elsewhere between a group's two reads, so that the second read
# comes from the disc and not from the drive's cache.
AWAY_READS = 40
# Places whose pointers did not change after which the scan gives up.
STEADY_LIMIT = 8

# The read failed, but the scan goes on with the next group.
_SKIPPED_ERRORS = (DeviceErrorCode.READ_FAILED, DeviceErrorCode.TIMEOUT)


class C2Examination(StrEnum):
    """The scan's result, in EAC's words."""

    FOUND = "C2 error information found"
    NOT_CAPABLE = "Probably not C2 capable"
    NONE_FOUND = "NO C2 errors found on this CD"
    NO_C2_READS = "Can't find matching C2 read mode"


@dataclass(frozen=True, slots=True)
class ExaminationProgress:
    scanned: int
    total: int


def examine_c2(
    drive: HardwareDrive,
    cancel: CancellationToken,
    *,
    progress: Callable[[ExaminationProgress], None] | None = None,
) -> C2Examination:
    """Scan the loaded disc in a session that may send C2 commands."""
    group_sectors = min(GROUP_SECTORS, drive.info.max_read_sectors)
    with drive.inspect(cancel) as session:
        return scan(session, cancel, group_sectors, progress=progress)


def scan(
    session: ReadSession,
    cancel: CancellationToken,
    group_sectors: int = GROUP_SECTORS,
    *,
    progress: Callable[[ExaminationProgress], None] | None = None,
) -> C2Examination:
    """Read every audio sector in groups until a C2 report settles the result."""
    groups = _groups(session, group_sectors)
    total = sum(count for _start, count in groups)
    scanned = 0
    steady = 0

    try:
        for index, (start, count) in enumerate(groups):
            first = _pointers(session, start, count, cancel)
            scanned += count
            if progress is not None:
                progress(ExaminationProgress(scanned, total))
            if first is None or not marks_part_of_a_byte(first):
                continue

            for away_start, away_count in _away_groups(groups, index):
                _pointers(session, away_start, away_count, cancel)
            second = _pointers(session, start, count, cancel)
            if second is not None and second != first:
                return C2Examination.FOUND

            steady += 1
            if steady >= STEADY_LIMIT:
                return C2Examination.NOT_CAPABLE
    except DeviceError as error:
        if error.code == DeviceErrorCode.UNSUPPORTED:
            return C2Examination.NO_C2_READS
        raise

    return C2Examination.NONE_FOUND


def marks_part_of_a_byte(masks: bytes) -> bool:
    """Whether some C2 pointer byte marks some, but not all, of its audio.

    Each pointer byte covers eight audio bytes, two stereo frames. A drive
    that flags whole stretches, or nothing, sets every pointer byte to 0 or
    255; an error the drive located marks only part of one.
    """
    if masks.count(0) == len(masks):
        return False

    frames = np.frombuffer(masks, dtype=np.uint8).reshape(-1, 2)
    pointers = (frames[:, 0] << 4) | frames[:, 1]
    return bool(np.any((pointers != 0) & (pointers != 0xFF)))


def _groups(session: ReadSession, group_sectors: int) -> list[tuple[int, int]]:
    groups = []
    for region_start, region_end in session.layout.audio_regions():
        for start in range(region_start, region_end, group_sectors):
            groups.append((start, min(group_sectors, region_end - start)))
    return groups


def _away_groups(groups: list[tuple[int, int]], index: int) -> list[tuple[int, int]]:
    """The groups after this one, continuing from the disc's start at its end."""
    others = groups[index + 1 :] + groups[:index]
    return others[:AWAY_READS]


def _pointers(
    session: ReadSession, start: int, count: int, cancel: CancellationToken
) -> bytes | None:
    """The C2 masks of one read, or None when the drive could not read it."""
    try:
        block = session.read(SectorAddress(start), SectorCount(count), cancel, c2=True)
    except DeviceError as error:
        if error.code in _SKIPPED_ERRORS:
            return None
        raise

    if block.c2_masks is None:
        raise DeviceError(DeviceErrorCode.UNSUPPORTED, "The read returned no C2 data")
    return block.c2_masks
