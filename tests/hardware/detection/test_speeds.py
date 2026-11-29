"""Drive-cache experiments must not inherit a previous low-speed request."""

from collections.abc import Callable
from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, SpeedSession
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.models.drive_speed import DriveSpeed, SpeedSettings
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.io import InconclusiveDetection
from openaudiocopy.devices.hardware.detection.model import DriveRecord, Outcome
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.detection.strategy import configure
from openaudiocopy.devices.hardware.interfaces import AudioTransfer

from .fakes import DetectionBackend, DetectionConnection


class RateBackend(DetectionBackend):
    def __init__(self, *, large_cache_at_low_rate: bool = False) -> None:
        super().__init__()
        self.info = replace(self.info, max_read_sectors=SectorCount(64))
        self.rate = 704
        self.supported_rates = (704, 1408, 4224)
        self.large_cache_at_low_rate = large_cache_at_low_rate
        self.speed_requests: list[int | None] = []
        self.first_audio_rate: int | None = None
        self.reject_speed = False
        self.report_rate = True
        self.after_speed: Callable[[], None] = lambda: None

    def connect(self, identifier: str, cancel: CancellationToken) -> RateConnection:
        connection = RateConnection(self)
        self.connections.append(connection)
        return connection


class RateConnection(DetectionConnection):
    def __init__(self, backend: RateBackend) -> None:
        super().__init__(backend)
        self.rates = backend

    def read_speed(self, cancel: CancellationToken) -> DriveSpeed:
        cancel.check()
        return DriveSpeed(
            self.rates.rate if self.rates.report_rate else None,
            self.rates.supported_rates[-1],
        )

    def set_read_speed(self, request: int | None, cancel: CancellationToken) -> None:
        cancel.check()
        backend = self.rates
        backend.speed_requests.append(request)
        if backend.reject_speed:
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "No speed control")
        backend.rate = (
            backend.supported_rates[-1]
            if request is None
            else next(rate for rate in backend.supported_rates if rate >= request)
        )
        large = backend.rate == (704 if backend.large_cache_at_low_rate else 4224)
        backend.capacity = 80 if large else 3
        backend.read_ahead = 20 if large else 0
        backend.after_speed()
        cancel.check()

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        if self.rates.first_audio_rate is None:
            self.rates.first_audio_rate = self.rates.rate
        return super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )


@pytest.mark.parametrize("large_cache_at_low_rate", [False, True])
def test_one_rule_handles_cache_changes_at_every_confirmed_rate(
    large_cache_at_low_rate: bool,
) -> None:
    backend = RateBackend(large_cache_at_low_rate=large_cache_at_low_rate)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock, restore_speed=1408)

    assert backend.first_audio_rate == 4224
    assert backend.speed_requests[0] is None
    assert backend.speed_requests[-1] == backend.rate == 1408
    assert result.cache.rule is not None, result.cache.caching.reason
    assert result.c2_cache.rule is not None, result.c2_cache.caching.reason
    assert "704, 1408, 4224" in result.cache.caching.reason
    configured = configure(drive, DriveRecord(result))

    with configured.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, SpeedSession)
        for number, rate in enumerate((704, 1408, 4224)):
            session.set_read_speed(rate, token)
            backend.cache.clear()
            target = SectorAddress(100 + number)
            backend.physical_reads[target] = 0
            backend.corrupt_first.add(target)
            first = session.read(target, SectorCount(1), token)
            fresh = session.read(target, SectorCount(1), token, bypass_cache=True)
            expected = backend.raw[target * 2352 : (target + 1) * 2352]
            assert first.pcm != expected
            assert fresh.fresh and fresh.pcm == expected


def test_unsupported_speed_keeps_only_current_rate_results() -> None:
    backend = DetectionBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock)

    assert result.cache.rule is not None
    assert result.cache.rule.tested_speeds == ()
    assert "Speed control was unavailable" in result.cache.caching.reason
    assert "Automatic and" not in result.cache.caching.reason


def test_failed_automatic_restore_cannot_label_numeric_cache_measurements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = RateBackend()
    original = RateConnection.set_read_speed
    automatic_requests = 0

    def set_speed(
        self: RateConnection, request: int | None, cancel: CancellationToken
    ) -> None:
        nonlocal automatic_requests
        if request is None:
            automatic_requests += 1
            if automatic_requests == 2:
                raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Restore rejected")
        original(self, request, cancel)

    monkeypatch.setattr(RateConnection, "set_read_speed", set_speed)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    with pytest.raises(InconclusiveDetection, match="restored after probing"):
        detect(drive, token, clock=backend.clock, restore_speed=1408)

    assert not backend.log
    assert backend.rate == 1408
    assert all(connection.closed for connection in backend.connections)


def test_expensive_numeric_maximum_cannot_prevent_testing_recovery_rates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = RateBackend()
    original_set_speed = RateConnection.set_read_speed
    read_requests: list[int | None] = []

    def set_speed(
        self: RateConnection, request: int | None, cancel: CancellationToken
    ) -> None:
        original_set_speed(self, request, cancel)
        # Same reported rate, different command behavior. Slow cache hits at the
        # explicit maximum cannot be accepted using the Automatic measurement.
        backend.slow_cache = request == 4224
        backend.command_seconds = 3 if request == 4224 else 0

    def record_audio_request() -> None:
        request = backend.speed_requests[-1]
        if not read_requests or read_requests[-1] != request:
            read_requests.append(request)

    monkeypatch.setattr(RateConnection, "set_read_speed", set_speed)
    backend.after_read = record_audio_request
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    result = detect(drive, token, clock=backend.clock, restore_speed=1408)

    assert result.cache.rule is not None, result.cache.caching.reason
    assert result.cache.rule.tested_speeds == (None, 704, 1408)
    assert "did not distinguish cached reads" in result.cache.caching.reason
    assert [rate for rate in read_requests if rate is not None][:3] == [1408, 704, 4224]
    assert backend.speed_requests[-1] == backend.rate == 1408
    # The budget is checked between native commands, including one final 3 s read.
    assert backend.elapsed < 604
    assert all(connection.closed for connection in backend.connections)

    configured = configure(drive, DriveRecord(result))
    with configured.open(configured.layout.media_id, cancel=token) as session:
        assert isinstance(session, SpeedSession)
        before = len(backend.speed_requests)
        with pytest.raises(DeviceError, match="not tested"):
            session.set_read_speed(4224, token)
        assert len(backend.speed_requests) == before
        session.set_read_speed(1408, token)
        assert session.read(
            SectorAddress(1000), SectorCount(1), token, bypass_cache=True
        ).fresh


def test_cancellation_after_speed_command_restores_configured_request() -> None:
    backend = RateBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    backend.after_speed = token.cancel

    with pytest.raises(JobCancelled):
        detect(drive, token, clock=backend.clock, restore_speed=1408)

    assert backend.speed_requests == [None, 1408]
    assert backend.rate == 1408
    assert not backend.log
    assert all(connection.closed for connection in backend.connections)


def test_unfinished_rate_validation_retains_only_previous_tested_speeds() -> None:
    backend = RateBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    def exhaust_time() -> None:
        if backend.rate == 704 and backend.log:
            backend.elapsed += 181

    backend.after_speed = exhaust_time
    result = detect(drive, token, clock=backend.clock)

    assert result.c2_support.outcome == Outcome.YES
    assert result.cache.caching.outcome == Outcome.YES
    assert result.cache.rule is not None
    assert result.cache.rule.tested_speeds == (None, 1408)
    assert "budget" in result.cache.caching.reason
    assert backend.speed_requests[-1] is None and backend.rate == 4224


def test_partial_probing_never_authorizes_an_untested_speed() -> None:
    backend = RateBackend(large_cache_at_low_rate=True)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    def delayed_command() -> None:
        backend.elapsed += 2.1

    backend.after_speed = delayed_command
    result = detect(drive, token, clock=backend.clock)
    assert result.cache.rule is not None, result.cache.caching.reason
    assert result.cache.rule.tested_speeds == (None, 1408, 4224)
    configured = configure(drive, DriveRecord(result))
    backend.after_speed = lambda: None

    with configured.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, SpeedSession)
        before = len(backend.speed_requests)
        with pytest.raises(DeviceError, match="not tested"):
            session.set_read_speed(704, token)
        assert len(backend.speed_requests) == before
        assert session.read(
            SectorAddress(100), SectorCount(1), token, bypass_cache=True
        ).fresh
        assert backend.speed_requests[-1] is None

        control = DriveControl(
            session, SpeedSettings(reduce_speed=True), lambda _: None
        )
        control.prepare(token)
        assert control.report.available_rates == (1408, 4224)
        assert set(backend.speed_requests[before:]) <= {None, 1408, 4224}
        assert control.restore()


def test_nominal_selection_uses_next_cache_tested_rate_and_restores_it() -> None:
    backend = RateBackend()
    backend.supported_rates = (1765, 2823, 4234)
    backend.rate = 1765
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    result = detect(drive, token, clock=backend.clock)
    configured = configure(drive, DriveRecord(result))
    backend.speed_requests.clear()

    with configured.open(drive.layout.media_id, cancel=token) as session:
        control = DriveControl(
            session,
            SpeedSettings(requested_kbps=2112, reduce_speed=True),
            lambda _: None,
        )
        control.prepare(token)
        assert backend.speed_requests[0] == 2823
        assert control.report.changes[0].requested_kbps == 2112
        assert control.report.changes[0].reported_kbps == 2823
        assert control.report.available_rates == (1765, 2823)
        assert control.restore()
        assert backend.speed_requests[-1] == 2823
        assert session.read(
            SectorAddress(100), SectorCount(1), token, bypass_cache=True
        ).fresh


def test_automatic_without_readback_does_not_authorize_numeric_requests() -> None:
    backend = RateBackend()
    backend.report_rate = False
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    result = detect(drive, token, clock=backend.clock)
    assert result.cache.rule is not None
    assert result.cache.rule.tested_speeds == (None,)
    configured = configure(drive, DriveRecord(result))

    with configured.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, SpeedSession)
        with pytest.raises(DeviceError, match="not tested"):
            session.set_read_speed(1408, token)
        assert session.read(
            SectorAddress(100), SectorCount(1), token, bypass_cache=True
        ).fresh
        assert backend.speed_requests[-1] is None


def test_previously_unsupported_speed_cannot_change_unchanged_mode_rule() -> None:
    backend = RateBackend()
    backend.reject_speed = True
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    result = detect(drive, token, clock=backend.clock)
    assert result.cache.rule is not None
    assert result.cache.rule.tested_speeds == ()
    configured = configure(drive, DriveRecord(result))

    with configured.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, SpeedSession)
        control = DriveControl(session, SpeedSettings(), lambda _: None)
        control.prepare(token)
        assert session.read(
            SectorAddress(100), SectorCount(1), token, bypass_cache=True
        ).fresh
        backend.reject_speed = False
        with pytest.raises(DeviceError, match="only the unchanged"):
            session.set_read_speed(None, token)
        with pytest.raises(DeviceError, match="must be selected"):
            session.read(SectorAddress(100), SectorCount(1), token, bypass_cache=True)


def test_cancelled_speed_change_is_reselected_before_another_fresh_read() -> None:
    backend = RateBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    result = detect(drive, token, clock=backend.clock)
    configured = configure(drive, DriveRecord(result))

    with configured.open(drive.layout.media_id, cancel=token) as session:
        assert isinstance(session, SpeedSession)
        session.set_read_speed(None, token)
        backend.after_speed = token.cancel
        with pytest.raises(JobCancelled):
            session.set_read_speed(704, token)
        assert backend.rate == 704
        backend.after_speed = lambda: None
        fresh = session.read(
            SectorAddress(100), SectorCount(1), CancellationToken(), bypass_cache=True
        )
        assert fresh.fresh
        assert backend.speed_requests[-1] is None and backend.rate == 4224


def test_gap_analysis_prepares_tested_automatic_without_an_extraction_controller() -> (
    None
):
    from openaudiocopy.core.analysis.gaps import GapStatus, analyze_gaps
    from openaudiocopy.core.models.disc import TrackIndex
    from openaudiocopy.core.models.recovery import SecureSettings
    from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule

    from ..fakes import full_toc, msf

    backend = RateBackend()
    toc = bytearray(full_toc(((1, 100, False),)))
    toc[34:37] = msf(4096)
    backend.snapshot = replace(backend.snapshot, toc=bytes(toc))
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    track = replace(
        drive.layout.tracks[0],
        indices=(TrackIndex(0, SectorAddress(98)),),
        pregap_known=True,
    )
    drive = drive.with_layout(replace(drive.layout, tracks=(track,)))
    drive = drive.with_cache_rule(
        CacheRule(
            CacheMethod.DISPLACE,
            SectorCount(128),
            SectorCount(32),
            tested_speeds=(None,),
        )
    )
    with drive.open(drive.layout.media_id, cancel=token) as session:
        results = analyze_gaps(
            session, drive.info, token, secure=SecureSettings(bypass_cache=True)
        )

    assert backend.speed_requests == [None]
    assert results[0].status == GapStatus.SOUND, results[0].reason
    assert results[0].measurement is not None
    assert results[0].measurement.observed_frames == 2 * 588


@pytest.mark.parametrize("larger_window_works", [False, True])
def test_failed_expansion_keeps_only_the_exact_previously_checked_rule(
    monkeypatch: pytest.MonkeyPatch, larger_window_works: bool
) -> None:
    from openaudiocopy.devices.hardware.capabilities import CacheRule
    from openaudiocopy.devices.hardware.detection import speeds
    from openaudiocopy.devices.hardware.detection.io import Samples

    backend = RateBackend(large_cache_at_low_rate=True)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    validate = speeds.validate_cache_rule
    checked: list[tuple[int, int]] = []

    def reject_changed_window(
        samples: Samples, rule: CacheRule, *, c2: bool = False
    ) -> int | None:
        checked.append((backend.rate, rule.eviction_sectors))
        # Moving a displacement window may invalidate its earlier successful
        # placement. The larger window must earn its own full set of checks.
        if (
            backend.speed_requests[-1] is None
            and rule.eviction_sectors >= 128
            and (not larger_window_works or rule.eviction_sectors == 128)
        ):
            return None
        return validate(samples, rule, c2=c2)

    monkeypatch.setattr(speeds, "validate_cache_rule", reject_changed_window)
    result = detect(drive, token, clock=backend.clock)
    assert result.cache.rule is not None, result.cache.caching.reason
    if larger_window_works:
        assert result.cache.rule.eviction_sectors == 256
        assert result.cache.rule.tested_speeds == (None, 704, 1408, 4224)
        assert {(704, 256), (1408, 256), (4224, 256)} <= set(checked)
    else:
        assert result.cache.rule.eviction_sectors == 32
        assert result.cache.rule.tested_speeds == (None, 1408)
        assert "did not pass" in result.cache.caching.reason
    assert backend.speed_requests[-1] is None


@pytest.mark.parametrize("restore_fails", [False, True])
def test_current_mode_rule_is_withheld_if_cleanup_can_change_the_speed(
    monkeypatch: pytest.MonkeyPatch, restore_fails: bool
) -> None:
    backend = RateBackend()
    backend.rate = 704
    original = RateConnection.set_read_speed
    requests = []

    def set_speed(
        self: RateConnection, request: int | None, cancel: CancellationToken
    ) -> None:
        requests.append(request)
        if len(requests) == 1:
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Command outcome unknown")
        original(self, request, cancel)
        if restore_fails:
            raise DeviceError(DeviceErrorCode.TIMEOUT, "No completion response")

    monkeypatch.setattr(RateConnection, "set_read_speed", set_speed)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    result = detect(drive, token, clock=backend.clock)

    assert requests == [None, None]
    assert result.cache.rule is None
    assert result.c2_cache.rule is None
    assert not configure(drive, DriveRecord(result)).info.supports_fresh_reads
