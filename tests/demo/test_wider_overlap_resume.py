"""Displaced packets survive an ordinary virtual read, save, and resume."""

from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.saved_audio import SavedAudio
from openaudiocopy.core.extraction.secure.reader import SecureReader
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
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.packet_placement import displaced_overlap_scenario
from openaudiocopy.outputs.saved_audio import SavedAudioStore
from openaudiocopy.persistence.records import RecordCodec


@pytest.mark.parametrize("shift", (-1193, 1193))
@pytest.mark.parametrize("interrupt", (False, True))
def test_virtual_recovery_reuses_displaced_reads_and_validates_next_tail(
    tmp_path: Path, shift: int, interrupt: bool
) -> None:
    scenario = displaced_overlap_scenario(shift)
    drive = scenario.drive
    plan = make_plan(drive.info, drive.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    available = SampleRange(SampleFramePosition(0), SampleFramePosition(80 * 588))
    settings = SecureSettings(quality=RecoveryQuality.LOW, align_reads=True)
    token = CancellationToken()
    with drive.open(drive.layout.media_id, cancel=token) as session:
        reader = SecureReader(
            session,
            drive.info,
            available,
            settings,
            saved=store.reading(ReadPass.COPY, 1),
            observe=lambda event: (
                token.cancel() if interrupt and event.attempt == 15 else None
            ),
        )
        previous = reader.read(SectorAddress(32), SectorCount(1), token)
        assert previous.pcm == AlbumPcm(drive.layout).read(
            scenario.preceding.start, SampleFrameCount(scenario.preceding.frames)
        )
        if interrupt:
            with pytest.raises(JobCancelled):
                reader.read(scenario.command_start, scenario.command_count, token)
            codec = RecordCodec(SavedAudio)
            snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
            assert len(snapshot.attempts) == 1
            assert snapshot.attempts[0].attempts == 15
            assert len(snapshot.attempts[0].observations) == 15
            token = CancellationToken()
            store = SavedAudioStore.reopen(snapshot, plan, token)
            reader = SecureReader(
                session,
                drive.info,
                available,
                settings,
                saved=store.reading(ReadPass.COPY, 1),
            )
            # Ordinary track Resume traverses saved preceding audio before
            # continuing the unfinished range, restoring its sequential anchor.
            restored = reader.read(SectorAddress(32), SectorCount(1), token)
            assert restored.pcm == previous.pcm
        result = reader.read(scenario.command_start, scenario.command_count, token)
        assert result.pcm == AlbumPcm(drive.layout).read(
            scenario.wanted.start, SampleFrameCount(scenario.wanted.frames)
        )
        completed = store.reading(ReadPass.COPY, 1).previous_read(
            drive.layout.media_id, token
        )
        assert completed is not None
        assert completed.attempts == settings.quality.attempts
        assert len(completed.observations) == settings.quality.attempts
        following = reader.read(SectorAddress(39), SectorCount(2), token)
        assert following.pcm == AlbumPcm(drive.layout).read(
            SampleFramePosition(39 * 588), SampleFrameCount(2 * 588)
        )
        assert not store.snapshot().attempts
        assert not reader.report.unresolved_ranges
