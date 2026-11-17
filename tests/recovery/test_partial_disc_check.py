"""Disc identity probes use complete sectors within retained frame coverage."""

from itertools import pairwise
from pathlib import Path

import pytest
from core.test_confirmed_portions import DRIVE, LAYOUT, PCM

from openaudiocopy.application.extraction_tasks.model import ExtractionTask
from openaudiocopy.application.extraction_tasks.validation import check_disc
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.units import SampleFramePosition
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.saved_audio import SavedAudioStore


def task_with_portions(tmp_path: Path, boundaries: tuple[int, ...]) -> ExtractionTask:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.COPY, 1)
    for first, last in pairwise(boundaries):
        saved.save_confirmed(
            (PcmBlock(SampleFramePosition(first), PCM[first * 4 : last * 4], True),),
            CancellationToken(),
        )
    return ExtractionTask(plan, tmp_path, 0, 0, saved=store.snapshot())


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize(
    "boundaries", [(2352, 2452, 2652, 2940), (2358, 2700, 3200, 3600)]
)
def test_identification_uses_aligned_union_of_accepted_portions(
    tmp_path: Path, changed: bool, boundaries: tuple[int, ...]
) -> None:
    task = task_with_portions(tmp_path, boundaries)
    data = bytearray(PCM)
    if changed:
        # Change an informative sample inside every possible chosen full sector.
        for frame in (2400, 3000):
            data[frame * 4] ^= 0x80
    drive = VirtualDrive(LAYOUT, MemoryPcm(bytes(data)))
    if changed:
        with pytest.raises(ValueError, match="audio differs"):
            check_disc(task, drive, CancellationToken())
    else:
        check_disc(task, drive, CancellationToken())


def test_too_short_coverage_does_not_issue_a_zero_sector_probe(tmp_path: Path) -> None:
    task = task_with_portions(tmp_path, (2358, 2500))
    with pytest.raises(ValueError, match="cannot identify"):
        check_disc(task, DRIVE, CancellationToken())
