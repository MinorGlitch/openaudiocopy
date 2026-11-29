"""Settled timeouts consume recovery attempts without supplying audio votes."""

from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadBlock
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.extraction.sequential import ReadPositionError
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.devices.virtual import GeneratedPcm, VirtualDrive
from openaudiocopy.outputs.saved_audio import SavedAudioStore

LAYOUT = DiscLayout(
    "timeout-test",
    (DiscTrack(1, SectorAddress(0), SectorAddress(100)),),
    SectorAddress(100),
)
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(100 * 588))


@pytest.mark.parametrize("count", [1, 48])
@pytest.mark.parametrize("failure", ["one timeout", "all timeouts", "wrong position"])
def test_finished_command_failure_preserves_budget_and_position_checks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    count: int,
    failure: str,
) -> None:
    source = GeneratedPcm()
    drive = VirtualDrive(LAYOUT, source)
    plan = make_plan(drive.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    calls = 0

    with drive.open(LAYOUT.media_id) as session:
        original = session.read

        def read(
            start: SectorAddress,
            amount: SectorCount,
            cancel: CancellationToken,
            *,
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> ReadBlock:
            nonlocal calls
            calls += 1
            if failure == "wrong position":
                raise ReadPositionError()
            if failure == "all timeouts" or calls == 1:
                raise DeviceError(DeviceErrorCode.TIMEOUT, "Command completed: timeout")
            return original(start, amount, cancel, bypass_cache=bypass_cache, c2=c2)

        monkeypatch.setattr(session, "read", read)
        reader = SecureReader(
            session,
            replace(drive.info, max_read_sectors=SectorCount(8)),
            AVAILABLE,
            SecureSettings(quality=RecoveryQuality.LOW, align_reads=False),
            saved=store.reading(ReadPass.COPY, 1),
        )

        if failure == "wrong position":
            with pytest.raises(ReadPositionError):
                reader.read(SectorAddress(10), SectorCount(count), CancellationToken())
            assert calls == 1
        elif failure == "all timeouts":
            wanted = SampleRange(
                SampleFramePosition(10 * 588),
                SampleFramePosition((10 + count) * 588),
            )
            with pytest.raises(SecureReadError):
                reader.prepare(wanted, CancellationToken(), lambda _: None)
            owners = store.reading(ReadPass.COPY, 1).read_work()
            assert calls == reader.report.read_errors == 16 * len(owners)
            assert all(owner.attempts == 16 for owner in owners)
            assert sum(owner.source.frames for owner in owners) == wanted.frames
            assert reader.report.independent_reads == 0
        else:
            result = reader.read(
                SectorAddress(10), SectorCount(count), CancellationToken()
            )
            assert result.pcm == source.read(
                SampleFramePosition(10 * 588), SampleFrameCount(count * 588)
            )
            assert reader.report.read_errors == 1
            assert reader.report.attempts == calls
            assert reader.report.independent_reads == calls - 1


def test_slow_timeout_round_preserves_unused_work_for_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = GeneratedPcm()
    drive = VirtualDrive(LAYOUT, source)
    plan = make_plan(drive.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.TEST, 1)
    settings = SecureSettings(quality=RecoveryQuality.HIGH, align_reads=False)
    elapsed = 0.0
    with drive.open(LAYOUT.media_id) as session:
        original = session.read

        def timeout(*args: object, **kwargs: object) -> ReadBlock:
            nonlocal elapsed
            elapsed += 6.0
            raise DeviceError(DeviceErrorCode.TIMEOUT, "Logical unit timeout")

        monkeypatch.setattr(session, "read", timeout)
        reader = SecureReader(
            session, drive.info, AVAILABLE, settings, saved=saved, clock=lambda: elapsed
        )
        with pytest.raises(DeviceError) as failed:
            reader.read(SectorAddress(10), SectorCount(1), CancellationToken())
        assert failed.value.code == DeviceErrorCode.STALLED
        assert reader.report.attempts == reader.report.read_errors == 16
        (owner,) = saved.read_work()
        assert owner.attempts == 16
        assert reader.report.independent_reads == 0

        monkeypatch.setattr(session, "read", original)
        resumed = SecureReader(session, drive.info, AVAILABLE, settings, saved=saved)
        block = resumed.read(SectorAddress(10), SectorCount(1), CancellationToken())
        assert block.pcm == source.read(
            SampleFramePosition(10 * 588), SampleFrameCount(588)
        )
        (owner,) = saved.read_work()
        assert (
            owner.attempts == 16 + resumed.report.attempts <= settings.quality.attempts
        )
