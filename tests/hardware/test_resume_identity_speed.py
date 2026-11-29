"""A new identity-check session must select the extraction's calibrated rate."""

from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.application.extraction_tasks.model import ExtractionTask
from openaudiocopy.application.extraction_tasks.validation import check_disc
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.models.drive_speed import SpeedSettings
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.units import SampleFramePosition
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.outputs.saved_audio import SavedAudioStore

from .test_cache_timing_safety_verifier import SpeedBackend


@pytest.mark.parametrize("tested", [(704,), (), (None, 704)])
@pytest.mark.parametrize("changed", [False, True])
def test_resume_identifies_audio_at_the_configured_tested_speed(
    tmp_path: Path, changed: bool, tested: tuple[int | None, ...]
) -> None:
    cancel = CancellationToken()
    backend = SpeedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, cancel)
    drive = drive.with_cache_rule(replace(backend.cache_rule(), tested_speeds=tested))
    plan = make_plan(drive.info, drive.layout, [1], {}, tmp_path)
    plan = replace(
        plan,
        settings=replace(
            plan.settings,
            secure=replace(plan.settings.secure, bypass_cache=True, use_c2=False),
            speed=SpeedSettings(requested_kbps=704),
        ),
    )
    store = SavedAudioStore.create(plan, tmp_path)
    start = SampleFramePosition(12 * 588)
    pcm = bytearray(backend.raw[12 * 2352 : 16 * 2352])
    if changed:
        pcm[0] ^= 1
    store.reading(ReadPass.TEST, 1).save_confirmed(
        (PcmBlock(start, bytes(pcm), observed=True),), cancel
    )
    task = ExtractionTask(plan, tmp_path, 0, 0, saved=store.snapshot())

    if changed:
        with pytest.raises(ValueError, match="audio differs"):
            check_disc(task, drive, cancel)
    else:
        check_disc(task, drive, cancel)
    assert backend.rate == (704 if tested == (704,) else 1408)
    assert backend.physical_reads[12]
