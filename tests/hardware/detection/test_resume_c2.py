"""Disc identity reads retain the format whose cache behavior was established."""

from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.application.extraction_tasks.model import ExtractionTask
from openaudiocopy.application.extraction_tasks.validation import check_disc
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.detection.model import (
    CacheDetection,
    Finding,
    Outcome,
)
from openaudiocopy.devices.hardware.detection.strategy import configure
from openaudiocopy.devices.hardware.interfaces import AudioTransfer
from openaudiocopy.outputs.saved_audio import SavedAudioStore

from .fakes import DetectionBackend, DetectionConnection
from .test_store_strategy import record_for


@pytest.mark.parametrize("changed", [False, True])
def test_resume_identity_keeps_c2_cache_format(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed: bool
) -> None:
    backend = DetectionBackend()
    original = DetectionConnection.read_audio
    formats = []

    def read_audio(
        self: DetectionConnection,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        formats.append(c2)
        capacity = backend.capacity
        if c2:
            # This drive caches PCM-only reads but not the C2 command format.
            backend.cache.clear()
            backend.capacity = 0
        try:
            return original(
                self, start, count, cancel, bypass_cache=bypass_cache, c2=c2
            )
        finally:
            backend.capacity = capacity

    monkeypatch.setattr(DetectionConnection, "read_audio", read_audio)
    record = record_for(backend)
    record = replace(
        record,
        detection=replace(
            record.detection,
            c2_cache=CacheDetection(
                Finding(Outcome.NO, "C2 format does not cache"),
                CacheRule(CacheMethod.UNCACHED),
            ),
        ),
    )
    token = CancellationToken()
    drive = configure(
        HardwareService(backend).load(backend.info.identifier, token), record
    )
    assert drive.secure_settings is not None and drive.secure_settings.use_c2
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=drive.secure_settings),
    )
    saved = SavedAudioStore.create(plan, tmp_path)
    start = SectorAddress(100)
    expected = backend.raw[start * 2352 : (start + 4) * 2352]
    saved.reading(ReadPass.COPY, 1).save(start, expected, token)
    task = ExtractionTask(plan, tmp_path, 0, 0, saved=saved.snapshot())

    if changed:
        pcm = bytearray(backend.raw)
        pcm[start * 2352] ^= 0x80
        backend.raw = bytes(pcm)
        with pytest.raises(ValueError, match="audio differs"):
            check_disc(task, drive, token)
    else:
        check_disc(task, drive, token)

    assert len(formats) == 1
    assert all(formats)
    assert backend.physical_reads[start] >= 1
