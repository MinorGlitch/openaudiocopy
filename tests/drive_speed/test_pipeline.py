"""Speed changes affect how audio is acquired, never its content or read limits."""

import wave
from pathlib import Path

import pytest
from support.drive_speed import (
    TRACK_BYTES,
    UNREADABLE_READS,
    ScratchReader,
    SimulatedTimeToken,
    SpeedBackend,
    SpeedConnection,
    job,
    recovery_requests,
    sectors,
    track_audio,
    warm_up,
)
from support.extraction_jobs import run_extraction, saved_manifest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceErrorCode, ReadBlock
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.drive_speed import (
    CD_RATE_KBPS,
    ControlStatus,
    ProgressEffect,
    SpeedReason,
    SpeedSettings,
)
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import (
    RECOVERY_ROUND,
    ReadMode,
    RecoveryQuality,
    RecoveryStatus,
)
from openaudiocopy.core.models.units import SECTOR_BYTES, SectorAddress, SectorCount
from openaudiocopy.devices.hardware.interfaces import AudioTransfer
from openaudiocopy.outputs.logfile import read_report


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
def test_requested_speed_remains_selected_without_changing_audio(
    tmp_path: Path, mode: OutputMode
) -> None:
    backend = SpeedBackend()
    engine = job(
        backend, tmp_path, SpeedSettings(requested_kbps=8 * CD_RATE_KBPS), mode=mode
    )
    result = run_extraction(engine.plan, engine.drive, engine.cancel)
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert backend.requests == [8 * CD_RATE_KBPS, 8 * CD_RATE_KBPS]
    assert backend.rate == 8 * CD_RATE_KBPS
    audio = b""
    for path in dict.fromkeys(t.output for t in result.tracks):
        with wave.open(str(path), "rb") as stream:
            audio += stream.readframes(stream.getnframes())
    assert audio == backend.raw
    assert all(
        e.status == ControlStatus.CONFIRMED for e in result.drive_control.changes
    )
    assert result.directory is not None and result.log_path is not None
    saved = saved_manifest(result)
    assert saved["result"]["drive_control"]["changes"][-1]["reason"] == "restore"
    assert "Selected read speed" not in read_report(result.log_path)


@pytest.mark.parametrize(
    ("quality", "readable_kbps", "reductions"),
    [
        (RecoveryQuality.LOW, 2112, [2112]),
        (RecoveryQuality.MEDIUM, 1408, [2112, 1056]),
        (RecoveryQuality.HIGH, 704, [2112, 1056, 528]),
    ],
)
def test_slowing_down_delivers_a_region_that_only_reads_at_lower_rates(
    tmp_path: Path,
    quality: RecoveryQuality,
    readable_kbps: int,
    reductions: list[int],
) -> None:
    backend = SpeedBackend()
    backend.sensitive = True
    backend.readable_kbps = readable_kbps

    result = job(
        backend, tmp_path, SpeedSettings(reduce_speed=True), quality=quality
    ).run()

    # The failed ordinary read of the block moves to the highest confirmed
    # rate at most half the current one, and its sectors are read there. The
    # failed read of sector 2 does the same, and so does every round in which
    # all of its rereads fail.
    assert result.phase == JobPhase.COMPLETED, result.failure
    # This drive takes every rate it is asked for.
    assert result.drive_control.available_rates == tuple(
        range(CD_RATE_KBPS, 24 * CD_RATE_KBPS + 1, CD_RATE_KBPS)
    )
    assert recovery_requests(result) == reductions
    sector_rounds = len(reductions) - 1
    assert sector_rounds <= quality.rounds

    # The reduction made for the block is judged by the reads of its sectors
    # at that rate. Where sector 2 fails there, it showed no progress. Each
    # later reduction is followed by a round of sector 2, and the last of
    # them reads it.
    effects = [ProgressEffect.IMPROVED]
    if sector_rounds:
        effects = [ProgressEffect.UNCHANGED] * sector_rounds
        effects.append(ProgressEffect.IMPROVED)
    assert [item.effect for item in result.drive_control.evaluations] == effects

    # Sectors 0-1 take one C2-clean read. The block after them takes one failed
    # read, and sectors 2 and 3 one read each at the first reduced rate. Where
    # sector 2 fails there too, it has a round at each further rate. Only the
    # last rate reads it, for a round of sixteen; at the others it leaves the
    # round after three failed rereads.
    commands = 1 + 1 + 2
    read_errors = 1
    if sector_rounds:
        failed_rereads = (sector_rounds - 1) * UNREADABLE_READS
        commands += failed_rereads + RECOVERY_ROUND
        read_errors += 1 + failed_rereads

    test, copy = result.tracks[0].passes
    assert test.recovery.status == RecoveryStatus.RECOVERED
    assert test.recovery.read_commands == commands
    assert test.recovery.read_errors == read_errors
    assert test.recovery.reread_ranges == (sectors(2, 2),)
    assert not test.recovery.suspicious_ranges

    # Eight sectors are far too few to earn a higher rate before Copy.
    assert copy.recovery.status == RecoveryStatus.C2_CLEAN
    assert copy.recovery.read_commands == 2
    assert track_audio(result, 1) == backend.raw[:TRACK_BYTES]
    assert track_audio(result, 2) == backend.raw[TRACK_BYTES:]
    assert backend.requests[-1] is None
    assert backend.rate == 24 * CD_RATE_KBPS


def test_without_reduction_the_region_is_delivered_as_suspicious(
    tmp_path: Path,
) -> None:
    backend = SpeedBackend()
    backend.sensitive = True

    result = job(backend, tmp_path, SpeedSettings()).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert backend.requests == [None, None]
    assert not result.drive_control.evaluations
    # Sectors 0-1 take one C2-clean read. The block after them fails its
    # ordinary read and is read sector by sector: one command each for sectors
    # 2 and 3, and for sector 2, which fails again, its only round, which it
    # leaves after three failed rereads.
    for read in result.tracks[0].passes:
        assert read.recovery.status == RecoveryStatus.SUSPICIOUS
        assert read.recovery.read_commands == 1 + 1 + 2 + UNREADABLE_READS
        assert read.recovery.read_errors == 1 + 1 + UNREADABLE_READS
        assert read.recovery.reread_ranges == (sectors(2, 2),)
        assert read.recovery.suspicious_ranges == (sectors(2, 1),)

    # No command returned sector 2, so it is delivered as silence. Sector 3
    # was read on its own.
    assert track_audio(result, 1) == (
        backend.raw[: 2 * SECTOR_BYTES]
        + bytes(SECTOR_BYTES)
        + backend.raw[3 * SECTOR_BYTES : TRACK_BYTES]
    )
    assert track_audio(result, 2) == backend.raw[TRACK_BYTES:]


def test_conflicting_reads_slow_down_until_a_round_confirms_every_frame(
    tmp_path: Path,
) -> None:
    backend = SpeedBackend()
    backend.pcm_conflicts = True

    result = job(
        backend,
        tmp_path,
        SpeedSettings(reduce_speed=True),
        quality=RecoveryQuality.MEDIUM,
        use_c2=False,
    ).run()

    # The round at 2112 confirms every frame but the one that differs in each
    # read. One open frame is not a confirmed block, so the rate is halved
    # again, and 1056 reads the frame.
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert recovery_requests(result) == [2112, 1056]
    first, second = result.drive_control.evaluations
    assert first.effect == ProgressEffect.UNCHANGED
    assert first.after.open_frames == 1
    assert second.effect == ProgressEffect.IMPROVED
    assert second.after.attempt == 2 + 2 * RECOVERY_ROUND

    # Two identical reads deliver sectors 0-1; the next block takes two
    # differing reads and a round at each reduced rate.
    test, copy = result.tracks[0].passes
    assert test.recovery.status == RecoveryStatus.RECOVERED
    assert test.recovery.read_commands == 2 + 2 + 2 * RECOVERY_ROUND
    assert test.recovery.read_errors == 0
    assert not test.recovery.suspicious_ranges
    assert copy.recovery.status == RecoveryStatus.CONSISTENT
    assert copy.recovery.read_commands == 2 + 2
    assert track_audio(result, 1) == backend.raw[:TRACK_BYTES]
    assert track_audio(result, 2) == backend.raw[TRACK_BYTES:]
    assert backend.requests[-1] is None


@pytest.mark.parametrize("ignored", [False, True])
def test_unsupported_or_ignored_request_does_not_block_good_audio(
    tmp_path: Path, ignored: bool
) -> None:
    backend = SpeedBackend()
    backend.ignore = ignored
    if not ignored:
        backend.set_error = DeviceErrorCode.UNSUPPORTED
    result = job(
        backend, tmp_path, SpeedSettings(requested_kbps=8 * CD_RATE_KBPS)
    ).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert bool([w for w in result.warnings if "speed" in w]) is not ignored
    expected = ControlStatus.UNCHANGED if ignored else ControlStatus.UNAVAILABLE
    assert result.drive_control.changes[0].status == expected


def test_cancel_after_set_restores_using_live_cleanup_token(tmp_path: Path) -> None:
    backend = SpeedBackend()
    token = CancellationToken()
    backend.after_speed = token.cancel
    result = job(
        backend, tmp_path, SpeedSettings(requested_kbps=8 * CD_RATE_KBPS), token=token
    ).run()
    assert result.phase == JobPhase.CANCELLED
    assert backend.rate == 8 * CD_RATE_KBPS
    assert backend.requests == [8 * CD_RATE_KBPS, 8 * CD_RATE_KBPS]


def test_media_change_never_restores_speed_on_new_disc(tmp_path: Path) -> None:
    backend = SpeedBackend()
    backend.after_speed = lambda: setattr(
        backend, "error", DeviceErrorCode.MEDIA_CHANGED
    )
    result = job(
        backend, tmp_path, SpeedSettings(requested_kbps=8 * CD_RATE_KBPS)
    ).run()
    assert result.phase == JobPhase.FAILED
    assert (
        result.failure is not None
        and result.failure.code == DeviceErrorCode.MEDIA_CHANGED.value
    )
    assert backend.requests == [8 * CD_RATE_KBPS]


def test_cached_responses_never_count_as_reads_at_any_speed(tmp_path: Path) -> None:
    backend = SpeedBackend()
    backend.fresh = False

    result = job(
        backend,
        tmp_path,
        SpeedSettings(requested_kbps=8 * CD_RATE_KBPS, reduce_speed=True),
    ).run()

    # Each block halves the rate until the lowest is reached. No rate turns a
    # cached response into a read.
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.drive_control.available_rates == tuple(
        range(CD_RATE_KBPS, 8 * CD_RATE_KBPS + 1, CD_RATE_KBPS)
    )
    assert recovery_requests(result) == [704, 352, 176]
    assert [item.effect for item in result.drive_control.evaluations] == [
        ProgressEffect.UNCHANGED,
        ProgressEffect.UNCHANGED,
        ProgressEffect.UNCHANGED,
    ]

    # A track is two blocks; each takes one ordinary command and one round.
    for track in result.tracks:
        for read in track.passes:
            assert read.recovery.status == RecoveryStatus.SUSPICIOUS
            assert read.recovery.read_commands == 2 * (1 + RECOVERY_ROUND)
            assert read.recovery.nonfresh_reads == read.recovery.read_commands
            assert read.recovery.read_errors == 0
        assert track_audio(result, track.number) == bytes(TRACK_BYTES)
    assert backend.rate == 8 * CD_RATE_KBPS


def test_sequential_reading_applies_automatic_without_probing(tmp_path: Path) -> None:
    backend = SpeedBackend()
    backend.rate = 704
    result = job(
        backend,
        tmp_path,
        SpeedSettings(reduce_speed=True),
        read_mode=ReadMode.SEQUENTIAL,
    ).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert backend.requests == [None, None]
    assert backend.rate == 4224
    assert not result.drive_control.available_rates
    assert not any(
        change.reason == SpeedReason.DISCOVERY
        for change in result.drive_control.changes
    )


def test_output_failure_keeps_configured_rate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_publish(**_kwargs: object) -> None:
        raise OSError("Scripted destination failure")

    monkeypatch.setattr("openaudiocopy.core.jobs.runner.publish_wave", fail_publish)
    backend = SpeedBackend()
    result = job(
        backend, tmp_path, SpeedSettings(requested_kbps=8 * CD_RATE_KBPS)
    ).run()

    assert result.phase == JobPhase.FAILED
    assert result.failure is not None and result.failure.code == "output_io"
    assert not result.outputs
    assert backend.rate == 8 * CD_RATE_KBPS
    assert result.drive_control.changes[-1].reason == SpeedReason.RESTORE
    assert result.drive_control.changes[-1].status == ControlStatus.CONFIRMED


def test_failed_restore_preserves_successful_audio_and_reports_failure(
    tmp_path: Path,
) -> None:
    backend = SpeedBackend()
    backend.after_read = lambda: setattr(
        backend, "set_error", DeviceErrorCode.UNSUPPORTED
    )
    result = job(backend, tmp_path, SpeedSettings(reduce_speed=True)).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert backend.rate == 24 * CD_RATE_KBPS
    restoration = result.drive_control.changes[-1]
    assert restoration.reason == SpeedReason.RESTORE
    assert restoration.status == ControlStatus.UNAVAILABLE
    assert any("restored" in warning for warning in result.warnings)
    with wave.open(str(result.tracks[0].output), "rb") as audio:
        assert audio.readframes(audio.getnframes()) == backend.raw[: 4 * 2352]


def test_unknown_initial_rate_is_never_restored_by_guessing(tmp_path: Path) -> None:
    backend = SpeedBackend()
    backend.query_error = DeviceErrorCode.UNSUPPORTED
    result = job(
        backend, tmp_path, SpeedSettings(requested_kbps=8 * CD_RATE_KBPS)
    ).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert backend.requests == [8 * CD_RATE_KBPS, 8 * CD_RATE_KBPS]
    assert result.drive_control.initial is None
    assert result.drive_control.changes[0].status == ControlStatus.UNCONFIRMED
    assert any("could not be determined" in warning for warning in result.warnings)


class DifferentScratchConnection(SpeedConnection):
    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        transfer = super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        if not c2:
            # Warm-up bytes deliberately disagree with every subsequent secure
            # observation. A successful warm-up must not become another read.
            return AudioTransfer(bytes(len(transfer.data)), fresh=True)
        return transfer


class DifferentScratchBackend(SpeedBackend):
    def connect(
        self, identifier: str, cancel: CancellationToken
    ) -> DifferentScratchConnection:
        connection = DifferentScratchConnection(self)
        self.connections.append(connection)
        return connection


def test_warm_up_audio_never_enters_test_or_copy_results(tmp_path: Path) -> None:
    backend = DifferentScratchBackend()
    result = job(
        backend,
        tmp_path,
        SpeedSettings(requested_kbps=8 * CD_RATE_KBPS, spin_up=True),
        token=SimulatedTimeToken(),
    ).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.drive_control.spin_up is not None
    assert result.drive_control.spin_up.reads == 8
    rendered = b""
    for track in result.tracks:
        assert len(track.passes) == 2
        assert track.passes[0].digest == track.passes[1].digest
        with wave.open(str(track.output), "rb") as audio:
            rendered += audio.readframes(audio.getnframes())
    assert rendered == backend.raw


class SlowScratchReader(ScratchReader):
    def __init__(self, clock: SimulatedTimeToken) -> None:
        super().__init__()
        self.clock = clock

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.clock.now += 1.8
        return super().read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)


def test_spin_up_does_not_start_a_read_after_wait_reaches_deadline() -> None:
    token = SimulatedTimeToken()
    reader = SlowScratchReader(token)
    report = warm_up(reader, token, []).report.spin_up

    assert report is not None and report.completed
    assert report.reads == 1
    assert report.seconds == pytest.approx(2.0)
