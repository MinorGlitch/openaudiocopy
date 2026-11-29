"""Slow timeouts retain work through both job-owned and catalog-owned Resume."""

import wave
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest
from core.test_secure_reader import PCM, drive
from recovery.jobs import resume_job, start_job

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadSession,
)
from openaudiocopy.core.jobs.model import JobPhase, PassComparison
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.outputs.saved_audio import SavedAudioStore


@pytest.mark.parametrize("catalog", [False, True])
@pytest.mark.parametrize("intermittent", [False, True])
def test_stalled_job_keeps_attempts_and_separate_passes_on_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, catalog: bool, intermittent: bool
) -> None:
    source = drive()
    quality = RecoveryQuality.HIGH
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(quality=quality, align_reads=False),
            use_accuraterip=False,
            use_ctdb=False,
        ),
        operation=ExtractionOperation.TEST_COPY,
    )
    calls = 0
    with source.open(source.layout.media_id) as session:
        session_type = type(session)
        read = session_type.read

    def slow_read(
        session: ReadSession,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        nonlocal calls
        calls += 1
        if intermittent and calls % 2 == 0:
            return read(session, start, count, cancel, bypass_cache=bypass_cache, c2=c2)
        raise DeviceError(DeviceErrorCode.TIMEOUT, "Logical unit timeout")

    # Intervening audio resets the failure streak, so only the pass deadline
    # can interrupt that case. A fresh Resume gets a new time interval.
    seconds = 25.0 if intermittent else 4.0
    job = partial(ExtractionJob, read_clock=lambda: seconds * calls)
    token = CancellationToken()
    with monkeypatch.context() as stalled:
        stalled.setattr(session_type, "read", slow_read)
        if catalog:
            stalled.setattr(
                "openaudiocopy.application.extraction_tasks.service.ExtractionJob", job
            )
            first = start_job(plan, source, token)
        else:
            first = job(plan, source, token).run()

    assert not token.cancelled
    assert first.phase == JobPhase.FAILED
    assert (
        first.failure is not None
        and first.failure.code == DeviceErrorCode.STALLED.value
    )
    assert first.saved_audio is not None and first.saved_audio.path.is_file()
    work = first.saved_audio.work
    assert all(owner.kind == ReadPass.TEST for owner in work)
    assert sum(owner.work.attempts for owner in work) == calls
    independent = first.tracks[0].passes[0].recovery.independent_reads
    if intermittent:
        assert "time limit" in first.failure.message
        assert 0 < independent < calls < 16
    else:
        assert calls == 16 and independent == 0
    assert not first.outputs

    if catalog:
        resumed = resume_job(
            plan, source, quality, CancellationToken(), lambda _: None
        ).result
    else:
        destination = tmp_path / "continued"
        destination.mkdir()
        plan = replace(plan, destination=destination)
        saved = SavedAudioStore.reopen(first.saved_audio, plan, CancellationToken())
        resumed = ExtractionJob(
            plan, source, CancellationToken(), saved_audio=saved
        ).run()

    assert resumed.phase == JobPhase.COMPLETED, resumed.failure
    assert resumed.tracks[0].comparison == PassComparison.MATCH
    assert all(read.independent for read in resumed.tracks[0].passes)
    with wave.open(str(resumed.outputs[0].path), "rb") as output:
        assert output.readframes(output.getnframes()) == PCM
