"""Extended recovery continues the saved attempts instead of starting again."""

import random
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_reader import AVAILABLE, PCM, drive
from recovery.jobs import resume_job, start_job

from openaudiocopy.application.recovery.retry import retry_qualities
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, ReadFault
from openaudiocopy.outputs.saved_audio import SavedAudioStore


@pytest.mark.parametrize("cancel_retry", [False, True])
def test_exhausted_high_continues_with_extended_and_preserves_cancelled_reads(
    tmp_path: Path, cancel_retry: bool
) -> None:
    source = drive(
        tuple(
            ReadFault(call, FaultKind.CORRUPT, corrupt_frames=(7,), disc_relative=True)
            # Keep this one position alternating while the forward traversal
            # also captures later audio between its recovery rounds.
            for call in range(1, 129, 2)
        )
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(quality=RecoveryQuality.HIGH),
        ),
    )
    failed = start_job(plan, source, CancellationToken())
    assert failed.phase == JobPhase.FAILED
    assert failed.saved_audio is not None
    assert failed.saved_audio.attempts[0].attempts == 64
    assert retry_qualities(plan, failed) == (RecoveryQuality.EXTENDED,)
    stored = SavedAudioStore(failed.saved_audio).reading(ReadPass.COPY, 1)
    original = stored.previous(
        failed.saved_audio.attempts[0].source,
        source.layout.media_id,
        CancellationToken(),
    )
    assert original is not None and len(original.observations) == 64
    token = CancellationToken()
    events = []

    def progress(event: JobProgress) -> None:
        if event.recovery is not None:
            events.append(event.recovery)
            if cancel_retry and event.recovery.attempt == 65:
                token.cancel()

    outcome = resume_job(plan, drive(), RecoveryQuality.EXTENDED, token, progress)
    if cancel_retry:
        assert outcome.result.phase == JobPhase.CANCELLED
        assert outcome.result.saved_audio is not None
        pending = outcome.result.saved_audio.attempts[0]
        assert pending.attempts == 65
        assert retry_qualities(outcome.plan, outcome.result) == (
            RecoveryQuality.EXTENDED,
        )
        reopened = SavedAudioStore.reopen(
            outcome.result.saved_audio, outcome.plan, CancellationToken()
        ).reading(ReadPass.COPY, 1)
        retained = reopened.previous(
            pending.source, source.layout.media_id, CancellationToken()
        )
        assert retained is not None and len(retained.observations) == 65
        assert tuple(b.pcm for b in retained.observations[:64]) == tuple(
            b.pcm for b in original.observations
        )
        outcome = resume_job(
            outcome.plan,
            drive(),
            RecoveryQuality.EXTENDED,
            CancellationToken(),
            lambda event: (
                events.append(event.recovery) if event.recovery is not None else None
            ),
        )

    result = outcome.result
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert outcome.plan.settings.secure.quality == RecoveryQuality.EXTENDED
    recovery = [event for event in events if event.source.start == 0]
    # Application progress is throttled, but cumulative read statistics include
    # every command: 80 for the failed block and 12 for the remaining audio.
    assert recovery[0].attempt == 65 and recovery[-1].attempt == 80
    assert all(65 <= event.attempt <= 80 for event in recovery)
    assert all(event.limit == 128 for event in recovery)
    assert result.tracks[0].passes[0].read_commands == 88
    with wave.open(str(result.outputs[0].path), "rb") as output:
        assert output.readframes(output.getnframes()) == PCM


def test_extended_keeps_all_unknown_originals_in_the_final_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = drive()
    high = SecureSettings(quality=RecoveryQuality.HIGH)
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=high),
    )
    store = SavedAudioStore.create(plan, tmp_path)
    with source.open(source.layout.media_id) as native:
        original_read = native.read
        calls = 0

        def unreadable_start(
            start: SectorAddress,
            count: SectorCount,
            cancel: CancellationToken,
            *,
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> ReadBlock:
            nonlocal calls
            calls += 1
            block = original_read(
                start, count, cancel, bypass_cache=bypass_cache, c2=c2
            )
            return replace(
                block, pcm=random.Random(6300 + calls).randbytes(128) + block.pcm[128:]
            )

        monkeypatch.setattr(native, "read", unreadable_start)
        reader = SecureReader(
            native, source.info, AVAILABLE, high, saved=store.reading(ReadPass.COPY, 1)
        )
        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(0), SectorCount(1), CancellationToken())
    assert calls == 64
    snapshot = store.snapshot()
    assert snapshot.attempts[0].attempts == 64

    extended = replace(high, quality=RecoveryQuality.EXTENDED)
    extended_plan = replace(plan, settings=replace(plan.settings, secure=extended))
    restored = SavedAudioStore.reopen(snapshot, extended_plan, CancellationToken())
    with source.open(source.layout.media_id) as native:
        retry = SecureReader(
            native,
            source.info,
            AVAILABLE,
            extended,
            saved=restored.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(SecureReadError):
            retry.read(SectorAddress(0), SectorCount(1), CancellationToken())

    assert retry.report.attempts == retry.report.independent_reads == 64
    pending = restored.snapshot().attempts[0]
    assert pending.attempts == 128 and pending.assessed
    assert len(pending.observations) == 128
    assert pending.unresolved
