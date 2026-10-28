from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.model import DriveRecord, Outcome
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.detection.strategy import configure, select_strategy

from .fakes import DetectionBackend


@pytest.mark.parametrize("ahead", [0, 2])
def test_detection_directly_configures_cache_and_alignment(ahead: int) -> None:
    backend = DetectionBackend(read_ahead=ahead)
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    result = detect(drive, token, clock=backend.clock)
    assert result.cache.caching.outcome == Outcome.YES
    assert result.cache.rule is not None
    assert result.cache.rule.read_ahead_sectors >= ahead
    assert result.accurate_stream.outcome == Outcome.YES
    assert result.c2_support.outcome == Outcome.YES
    assert result.c2_reliable.outcome == Outcome.INCONCLUSIVE
    selected = configure(drive, DriveRecord(result))
    assert selected.info.supports_fresh_reads and selected.info.requires_cache_bypass
    assert selected.secure_settings is not None
    assert (
        not selected.secure_settings.align_reads and not selected.secure_settings.use_c2
    )
    assert all(item.closed for item in backend.connections)


@pytest.mark.parametrize("fault", ["reliable", "missed", "clean", "all"])
def test_c2_reliability_requires_observed_errors_and_independent_comparison(
    fault: str,
) -> None:
    backend = DetectionBackend()
    backend.c2_fault = fault
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    result = detect(drive, token, clock=backend.clock)
    expected = {
        "reliable": Outcome.YES,
        "missed": Outcome.NO,
        "clean": Outcome.INCONCLUSIVE,
        "all": Outcome.INCONCLUSIVE,
    }
    assert result.c2_reliable.outcome == expected[fault]
    assert select_strategy(DriveRecord(result)).secure.use_c2 == (fault == "reliable")


def test_slow_cache_is_inconclusive_rather_than_falsely_uncached() -> None:
    backend = DetectionBackend()
    backend.slow_cache = True
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    result = detect(drive, token, clock=backend.clock)
    assert result.cache.caching.outcome == Outcome.INCONCLUSIVE
    assert result.cache.rule is None
    assert not configure(drive, DriveRecord(result)).info.supports_fresh_reads
    assert select_strategy(DriveRecord(result)).secure.align_reads


def test_c2_rejection_does_not_discard_other_detection_results() -> None:
    backend = DetectionBackend()
    backend.c2_supported = False
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    result = detect(drive, token, clock=backend.clock)
    assert result.c2_support.outcome == Outcome.NO
    assert (
        result.cache.rule is not None and result.accurate_stream.outcome == Outcome.YES
    )


def test_shifted_audio_enables_alignment_and_silence_remains_inconclusive() -> None:
    backend = DetectionBackend()
    token = CancellationToken()
    backend.shift = True
    drive = HardwareService(backend).load(backend.info.identifier, token)
    shifted = detect(drive, token, clock=backend.clock)
    assert shifted.accurate_stream.outcome == Outcome.NO
    assert select_strategy(DriveRecord(shifted)).secure.align_reads
    backend.shift = False
    backend.raw = bytes(len(backend.raw))
    backend.cache.clear()
    silent = detect(drive, token, clock=backend.clock)
    assert silent.accurate_stream.outcome == Outcome.INCONCLUSIVE


def test_c2_cache_is_not_assumed_to_be_evicted_by_pcm_reads() -> None:
    backend = DetectionBackend()
    backend.separate_c2_cache = True
    backend.c2_fault = "reliable"
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    result = detect(drive, token, clock=backend.clock)
    assert result.cache.rule is not None
    assert result.c2_support.outcome == Outcome.YES
    assert result.c2_cache.rule is None
    assert not select_strategy(DriveRecord(result)).secure.use_c2


@pytest.mark.parametrize("failure", ["cancel", "media"])
def test_detection_aborts_on_cancellation_or_changed_media(failure: str) -> None:
    backend = DetectionBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    if failure == "cancel":
        backend.after_read = token.cancel
    else:
        backend.after_read = lambda: setattr(
            backend, "snapshot", replace(backend.snapshot, generation="changed")
        )
    with pytest.raises(JobCancelled if failure == "cancel" else DeviceError):
        detect(drive, token, clock=backend.clock)
    assert all(item.closed for item in backend.connections)
