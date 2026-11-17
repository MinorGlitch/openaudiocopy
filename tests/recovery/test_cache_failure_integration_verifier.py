"""Independent verification of cache-error collection, publication and Resume."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.application.recovery.results import _reads
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    CachePreparationError,
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadRequest,
    ReadSession,
)
from openaudiocopy.core.extraction.saved_audio import SavedAudio
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import (
    RecoveryQuality,
    RecoveryReport,
    SecureSettings,
)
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
from openaudiocopy.persistence.records import RecordCodec

LAYOUT = DiscLayout(
    "cache-failure-review",
    (DiscTrack(1, SectorAddress(0), SectorAddress(600)),),
    SectorAddress(600),
)
SOURCE = GeneratedPcm()
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(600 * 588))
SETTINGS = SecureSettings(quality=RecoveryQuality.LOW, align_reads=False)


class CacheFailingSession:
    def __init__(
        self,
        source: ReadSession,
        failures: frozenset[int],
        *,
        cache_error: bool = True,
    ) -> None:
        self.source = source
        self.failures = failures
        self.cache_error = cache_error
        self.requests: list[ReadRequest] = []

    @property
    def layout(self) -> DiscLayout:
        return self.source.layout

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        cancel.check()
        self.requests.append(ReadRequest(start, count))
        if len(self.requests) in self.failures:
            cause = DeviceError(DeviceErrorCode.READ_FAILED, "Injected read failure")
            if self.cache_error:
                raise CachePreparationError(cause, SectorAddress(550), SectorCount(8))
            raise cause
        return self.source.read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)


class GroupedCacheFailingSession(CacheFailingSession):
    @property
    def group_read_limit(self) -> int:
        return 8

    def read_group(
        self,
        requests: tuple[ReadRequest, ...],
        cancel: CancellationToken,
        *,
        before_read: Callable[[int], None],
        received: Callable[[int, ReadBlock], None],
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> None:
        for index, request in enumerate(requests):
            before_read(index)
            received(
                index,
                self.read(
                    request.start,
                    request.count,
                    cancel,
                    bypass_cache=bypass_cache,
                    c2=c2,
                ),
            )


@pytest.mark.parametrize("failure", [1, 9])
def test_grouped_cache_failure_preserves_clean_policy_and_packet_size(
    failure: int,
) -> None:
    drive = VirtualDrive(LAYOUT, SOURCE)
    with drive.open(LAYOUT.media_id) as native:
        session = GroupedCacheFailingSession(native, frozenset({failure}))
        reader = SecureReader(session, drive.info, AVAILABLE, SETTINGS)
        output = reader.read(SectorAddress(10), SectorCount(496), CancellationToken())

    assert output.pcm == SOURCE.read(
        SampleFramePosition(10 * 588), SampleFrameCount(496 * 588)
    )
    assert reader.report.read_errors == reader.report.cache_read_errors == 1
    assert not reader.report.recovered_ranges
    assert all(request.count == 64 for request in session.requests)
    assert reader.report.independent_reads == 16
    assert len(session.requests) == reader.report.attempts == 17


@pytest.mark.parametrize("grouped", [False, True])
@pytest.mark.parametrize("c2", [False, True])
@pytest.mark.parametrize("failure_count", [1, 16])
def test_serialized_cache_failure_resumes_without_audio_recovery(
    tmp_path: Path, grouped: bool, c2: bool, failure_count: int
) -> None:
    drive = VirtualDrive(LAYOUT, SOURCE)
    settings = replace(SETTINGS, use_c2=c2, quality=RecoveryQuality.MEDIUM)
    plan = make_plan(drive.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    token = CancellationToken()
    count = SectorCount(124 if grouped else 62)
    wrapper = GroupedCacheFailingSession if grouped else CacheFailingSession

    def checkpoint() -> None:
        if any(
            attempt.cache_read_errors == failure_count
            for attempt in store.snapshot().attempts
        ):
            token.cancel()
            token.check()

    store.changed = checkpoint
    with drive.open(LAYOUT.media_id) as native:
        session = wrapper(native, frozenset(range(1, failure_count + 1)))
        reader = SecureReader(
            session,
            drive.info,
            AVAILABLE,
            settings,
            saved=store.reading(ReadPass.COPY, 1),
            checkpoint=lambda *_args: None,
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(10), count, token)
        assert len(session.requests) == failure_count

    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
    failed = [attempt for attempt in snapshot.attempts if attempt.cache_read_errors]
    assert len(failed) == 1
    assert failed[0].attempts == failed[0].cache_read_errors == failure_count
    assert not failed[0].recovering and not failed[0].observations
    resumed = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    with drive.open(LAYOUT.media_id) as native:
        session = wrapper(native, frozenset())
        retry = SecureReader(
            session,
            drive.info,
            AVAILABLE,
            settings,
            saved=resumed.reading(ReadPass.COPY, 1),
        )
        output = retry.read(SectorAddress(10), count, CancellationToken())
    assert output.pcm == SOURCE.read(
        SampleFramePosition(10 * 588), SampleFrameCount(count * 588)
    )
    assert len(session.requests) == (2 if grouped else 1) * settings.clean_reads
    assert not retry.report.recovered_ranges
    assert not resumed.snapshot().attempts
    combined = _reads(reader.report, retry.report)
    assert combined.read_errors == combined.cache_read_errors == failure_count
    report_codec = RecordCodec(RecoveryReport)
    assert (
        report_codec.decode(report_codec.encode(combined), RecoveryReport) == combined
    )


@pytest.mark.parametrize("grouped", [False, True])
def test_all_cache_failures_remain_bounded_without_target_subdivision(
    grouped: bool,
) -> None:
    drive = VirtualDrive(LAYOUT, SOURCE)
    wrapper = GroupedCacheFailingSession if grouped else CacheFailingSession
    with drive.open(LAYOUT.media_id) as native:
        session = wrapper(native, frozenset(range(1, 1000)))
        reader = SecureReader(session, drive.info, AVAILABLE, SETTINGS)
        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(10), SectorCount(62), CancellationToken())
    assert len(session.requests) == SETTINGS.quality.attempts
    assert all(request.count == 64 for request in session.requests)
    assert (
        reader.report.read_errors
        == reader.report.cache_read_errors
        == len(session.requests)
    )
    assert reader.report.independent_reads == 0


def test_target_failure_still_subdivides_and_is_not_a_cache_error() -> None:
    drive = VirtualDrive(LAYOUT, SOURCE)
    with drive.open(LAYOUT.media_id) as native:
        session = CacheFailingSession(native, frozenset({1}), cache_error=False)
        reader = SecureReader(session, drive.info, AVAILABLE, SETTINGS)
        output = reader.read(SectorAddress(10), SectorCount(62), CancellationToken())
    assert output.pcm == SOURCE.read(
        SampleFramePosition(10 * 588), SampleFrameCount(62 * 588)
    )
    assert reader.report.read_errors == 1 and reader.report.cache_read_errors == 0
    assert any(request.count < 64 for request in session.requests[1:])
