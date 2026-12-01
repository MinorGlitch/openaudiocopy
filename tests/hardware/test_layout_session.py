"""Discovered layouts and addressed subchannels obey hardware session safety."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from support.scripted_drive import FakeBackend, FakeConnection, full_toc

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import (
    DiscLayout,
    DiscSession,
    DiscTrack,
    TrackIndex,
    TrackKind,
)
from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import SectorRead, audio_regions
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.interfaces import MediaSnapshot
from openaudiocopy.devices.hardware.session import HardwareSession


class SubchannelBackend(FakeBackend):
    def __init__(self) -> None:
        super().__init__()
        self.subchannel_reads: list[tuple[int, int]] = []
        self.subchannel_override: bytes | None = None
        self.subchannel_error: DeviceErrorCode | None = None
        self.media_calls = 0

    def connect(
        self, identifier: str, cancel: CancellationToken
    ) -> SubchannelConnection:
        cancel.check()
        assert identifier == self.info.identifier
        connection = SubchannelConnection(self)
        self.connections.append(connection)
        return connection


class SubchannelConnection(FakeConnection):
    def __init__(self, backend: SubchannelBackend) -> None:
        super().__init__(backend)
        self.script = backend

    def media(self, cancel: CancellationToken) -> MediaSnapshot:
        self.script.media_calls += 1
        return super().media(cancel)

    def read_subchannel(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        cancel.check()
        self.script.subchannel_reads.append((start, count))
        if self.script.subchannel_error is not None:
            raise DeviceError(self.script.subchannel_error, "Scripted subchannel error")
        data = b"".join(
            bytes((sector % 256,)) * 96 for sector in range(start, start + count)
        )
        self.script.after_read()
        if self.script.subchannel_override is not None:
            return self.script.subchannel_override
        return data


def track(
    number: int, start: int, end: int, kind: TrackKind = TrackKind.AUDIO
) -> DiscTrack:
    return DiscTrack(number, SectorAddress(start), SectorAddress(end), kind)


def direct_session(backend: SubchannelBackend, layout: DiscLayout) -> HardwareSession:
    return HardwareSession(
        backend.connect(backend.info.identifier, CancellationToken()),
        layout,
        backend.snapshot,
        backend.info,
        None,
    )


def test_subchannel_reads_include_data_and_check_media_before_and_after() -> None:
    backend = SubchannelBackend()
    backend.snapshot = replace(
        backend.snapshot, toc=full_toc(((1, 0, False), (2, 4, True)))
    )
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.inspect(token) as session:
        before = backend.media_calls
        assert session.read_subchannel(SectorAddress(3), SectorCount(2), token) == (
            bytes((3,)) * 96 + bytes((4,)) * 96
        )
        assert backend.media_calls == before + 2
    assert backend.subchannel_reads == [(3, 2)]
    assert backend.reads == 0


@pytest.mark.parametrize("change", ["generation", "toc", "removed"])
def test_subchannel_media_change_discards_result_and_permanently_invalidates_session(
    change: str,
) -> None:
    backend = SubchannelBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    original = backend.snapshot

    def change_media() -> None:
        if change == "generation":
            backend.snapshot = replace(original, generation="replacement")
        elif change == "toc":
            backend.snapshot = replace(
                original, toc=full_toc(((1, 0, False), (2, 5, False)))
            )
        else:
            backend.error = DeviceErrorCode.NO_MEDIA

    backend.after_read = change_media
    with drive.inspect(token) as session:
        with pytest.raises(DeviceError) as caught:
            session.read_subchannel(SectorAddress(0), SectorCount(1), token)
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
        backend.snapshot, backend.error = original, None
        with pytest.raises(DeviceError) as caught:
            session.read_subchannel(SectorAddress(0), SectorCount(1), token)
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
    assert backend.subchannel_reads == [(0, 1)]


@pytest.mark.parametrize(
    "failure",
    [
        DeviceErrorCode.NO_MEDIA,
        DeviceErrorCode.DISCONNECTED,
        DeviceErrorCode.MEDIA_CHANGED,
    ],
)
def test_subchannel_native_media_failure_invalidates_session(
    failure: DeviceErrorCode,
) -> None:
    backend = SubchannelBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    backend.subchannel_error = failure
    with drive.inspect(token) as session:
        with pytest.raises(DeviceError) as caught:
            session.read_subchannel(SectorAddress(0), SectorCount(1), token)
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED
        backend.subchannel_error = None
        with pytest.raises(DeviceError) as caught:
            session.read_subchannel(SectorAddress(0), SectorCount(1), token)
        assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED


@pytest.mark.parametrize("size", [0, 95, 97, 191, 193])
def test_subchannel_requires_exact_raw_transfer_length(size: int) -> None:
    backend = SubchannelBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    backend.subchannel_override = bytes(size)
    with drive.inspect(token) as session, pytest.raises(DeviceError) as caught:
        session.read_subchannel(SectorAddress(0), SectorCount(2), token)
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize("during", [False, True])
def test_subchannel_cancellation_discards_payload_and_releases_resources(
    during: bool,
) -> None:
    backend = SubchannelBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.inspect(token) as session:
        if during:
            backend.after_read = token.cancel
        else:
            token.cancel()
        with pytest.raises(JobCancelled):
            session.read_subchannel(SectorAddress(0), SectorCount(1), token)
    assert len(backend.subchannel_reads) == int(during)
    assert all(connection.closed for connection in backend.connections)
    with drive.inspect(CancellationToken()):
        pass


def test_subchannel_checks_thread_ownership_and_shared_read_lock() -> None:
    backend = SubchannelBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.inspect(token) as session:
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(
                session.read_subchannel, SectorAddress(0), SectorCount(1), token
            )
            with pytest.raises(DeviceError) as caught:
                future.result()
            assert caught.value.code == DeviceErrorCode.BUSY
        assert backend.subchannel_reads == []

        def nested_read() -> None:
            with pytest.raises(DeviceError) as caught:
                session.read(SectorAddress(0), SectorCount(1), token)
            assert caught.value.code == DeviceErrorCode.BUSY

        backend.after_read = nested_read
        assert session.read_subchannel(
            SectorAddress(0), SectorCount(1), token
        ) == bytes(96)
    with pytest.raises(DeviceError) as caught:
        session.read_subchannel(SectorAddress(0), SectorCount(1), token)
    assert caught.value.code == DeviceErrorCode.CLOSED
    assert backend.reads == 0


@pytest.mark.parametrize("native_rejects", [False, True])
def test_subchannel_unsupported_is_explicit_and_does_not_close_session(
    native_rejects: bool,
) -> None:
    backend = SubchannelBackend() if native_rejects else FakeBackend()
    if isinstance(backend, SubchannelBackend):
        backend.subchannel_error = DeviceErrorCode.UNSUPPORTED
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.inspect(token) as session:
        with pytest.raises(DeviceError) as caught:
            session.read_subchannel(SectorAddress(0), SectorCount(1), token)
        assert caught.value.code == DeviceErrorCode.UNSUPPORTED
        session.check_media(token)


@pytest.mark.parametrize(
    ("start", "count", "accepted"),
    [
        (0, 2, True),
        (3, 2, True),
        (6, 2, True),
        (8, 1, False),
        (7, 2, False),
        (19, 1, False),
        (20, 4, True),
        (24, 1, False),
        (-1, 1, True),
        (-150, 1, True),
        (-151, 1, False),
        (0, 0, False),
        (0, 5, False),
    ],
)
def test_subchannel_bounds_include_first_pregap_but_exclude_session_lead_ins(
    start: int, count: int, accepted: bool
) -> None:
    backend = SubchannelBackend()
    layout = DiscLayout(
        "fixture",
        (track(1, 2, 4), track(2, 4, 8, TrackKind.DATA), track(3, 20, 24)),
        SectorAddress(24),
        (
            DiscSession(1, 1, 2, SectorAddress(8)),
            DiscSession(2, 3, 3, SectorAddress(24)),
        ),
    )
    session = direct_session(backend, layout)
    if accepted:
        assert (
            len(
                session.read_subchannel(
                    SectorAddress(start), SectorCount(count), CancellationToken()
                )
            )
            == count * 96
        )
    else:
        with pytest.raises(DeviceError) as caught:
            session.read_subchannel(
                SectorAddress(start), SectorCount(count), CancellationToken()
            )
        assert caught.value.code == DeviceErrorCode.OUT_OF_RANGE
        assert backend.subchannel_reads == []


def test_enriched_drive_preserves_features_lock_and_loaded_snapshot() -> None:
    backend = SubchannelBackend()
    token = CancellationToken()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, token)
        .with_read_features(
            CacheRule(CacheMethod.UNCACHED), SecureSettings(use_c2=True)
        )
    )
    enriched = replace(
        drive.layout,
        tracks=tuple(
            replace(
                item,
                indices=(TrackIndex(1, item.start),),
                pregap_known=True,
                indices_complete=True,
            )
            for item in drive.layout.tracks
        ),
    )
    updated = drive.with_layout(enriched)
    assert updated.info == drive.info and updated.identity == drive.identity
    assert updated.secure_settings == drive.secure_settings
    with updated.open(updated.layout.media_id) as session:
        assert session.layout is enriched
        with pytest.raises(DeviceError) as caught, drive.open(drive.layout.media_id):
            pytest.fail("The enriched drive must share the original lock")
        assert caught.value.code == DeviceErrorCode.BUSY
        block = session.read(SectorAddress(3), SectorCount(2), token, c2=True)
        assert block.pcm == backend.raw[3 * 2352 : 5 * 2352]
        assert block.fresh

    backend.snapshot = replace(backend.snapshot, generation="replacement")
    with pytest.raises(DeviceError) as caught, updated.open(updated.layout.media_id):
        pytest.fail("Discovery must not replace the original media snapshot")
    assert caught.value.code == DeviceErrorCode.MEDIA_CHANGED


@pytest.mark.parametrize(
    "change", ["media", "lead_out", "sessions", "start", "end", "kind", "number"]
)
def test_enriched_drive_rejects_changed_toc_geometry(change: str) -> None:
    backend = SubchannelBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    original = drive.layout
    first, second = original.tracks
    if change == "media":
        enriched = replace(original, media_id="other")
    elif change == "lead_out":
        enriched = replace(
            original,
            lead_out=SectorAddress(9),
            sessions=(DiscSession(1, 1, 2, SectorAddress(9)),),
        )
    elif change == "sessions":
        enriched = replace(
            original,
            sessions=(
                DiscSession(1, 1, 1, SectorAddress(4)),
                DiscSession(2, 2, 2, SectorAddress(8)),
            ),
        )
    elif change == "start":
        enriched = replace(
            original, tracks=(first, replace(second, start=SectorAddress(5)))
        )
    elif change == "end":
        enriched = replace(
            original, tracks=(replace(first, end=SectorAddress(3)), second)
        )
    elif change == "kind":
        enriched = replace(
            original, tracks=(first, replace(second, kind=TrackKind.DATA))
        )
    else:
        enriched = replace(
            original,
            tracks=(replace(first, number=2), replace(second, number=3)),
            sessions=(DiscSession(1, 2, 3, SectorAddress(8)),),
        )
    with pytest.raises(ValueError, match="loaded TOC or media"):
        drive.with_layout(enriched)


def test_audio_and_cache_use_discovered_pregaps_and_exclude_data_pregaps() -> None:
    backend = SubchannelBackend()
    first = replace(
        track(1, 2, 4),
        indices=(TrackIndex(0, SectorAddress(0)), TrackIndex(1, SectorAddress(2))),
    )
    second = replace(
        track(2, 4, 8, TrackKind.DATA),
        indices=(TrackIndex(0, SectorAddress(3)), TrackIndex(1, SectorAddress(4))),
    )
    layout = DiscLayout("fixture", (first, second), SectorAddress(8))
    session = direct_session(backend, layout)
    token = CancellationToken()
    assert (
        session.read(SectorAddress(0), SectorCount(3), token).pcm
        == backend.raw[: 3 * 2352]
    )
    assert audio_regions(layout) == (SectorRead(SectorAddress(0), SectorCount(3)),)
    for start, count in ((2, 2), (3, 1), (4, 1)):
        with pytest.raises(DeviceError) as caught:
            session.read(SectorAddress(start), SectorCount(count), token)
        assert caught.value.code == DeviceErrorCode.OUT_OF_RANGE
    assert backend.reads == 1


def test_unknown_data_pregap_withholds_unsafe_audio_and_cache_regions() -> None:
    backend = SubchannelBackend()
    layout = DiscLayout(
        "fixture",
        (track(1, 0, 4), replace(track(2, 4, 8, TrackKind.DATA), pregap_known=False)),
        SectorAddress(8),
    )
    session = direct_session(backend, layout)
    with pytest.raises(DeviceError) as caught:
        session.read(SectorAddress(0), SectorCount(1), CancellationToken())
    assert caught.value.code == DeviceErrorCode.OUT_OF_RANGE
    assert audio_regions(layout) == ()
    assert backend.reads == 0


def test_audio_and_cache_regions_never_merge_adjacent_sessions() -> None:
    backend = SubchannelBackend()
    layout = DiscLayout(
        "fixture",
        (track(1, 0, 4), track(2, 4, 8)),
        SectorAddress(8),
        (
            DiscSession(1, 1, 1, SectorAddress(4)),
            DiscSession(2, 2, 2, SectorAddress(8)),
        ),
    )
    session = direct_session(backend, layout)
    with pytest.raises(DeviceError) as caught:
        session.read(SectorAddress(3), SectorCount(2), CancellationToken())
    assert caught.value.code == DeviceErrorCode.OUT_OF_RANGE
    assert audio_regions(layout) == (
        SectorRead(SectorAddress(0), SectorCount(4)),
        SectorRead(SectorAddress(4), SectorCount(4)),
    )
    with pytest.raises(DeviceError) as caught:
        session.read_subchannel(SectorAddress(3), SectorCount(2), CancellationToken())
    assert caught.value.code == DeviceErrorCode.OUT_OF_RANGE


def test_subchannel_does_not_change_audio_freshness_or_acquisition_ids() -> None:
    backend = SubchannelBackend()
    layout = DiscLayout("fixture", (track(1, 0, 8),), SectorAddress(8))
    session = direct_session(backend, layout)
    token = CancellationToken()
    first = session.read(SectorAddress(0), SectorCount(1), token)
    elapsed = session.read_seconds
    assert session.read_subchannel(SectorAddress(0), SectorCount(1), token) == bytes(96)
    assert session.read_seconds == elapsed
    second = session.read(SectorAddress(0), SectorCount(1), token)
    assert (first.acquisition_id, second.acquisition_id) == (1, 2)


def test_malformed_subchannel_result_releases_lock_for_a_later_read() -> None:
    backend = SubchannelBackend()
    layout = DiscLayout("fixture", (track(1, 0, 8),), SectorAddress(8))
    session = direct_session(backend, layout)
    token = CancellationToken()
    backend.subchannel_override = b""
    with pytest.raises(DeviceError) as caught:
        session.read_subchannel(SectorAddress(1), SectorCount(1), token)
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE
    backend.subchannel_override = None
    assert (
        session.read_subchannel(SectorAddress(1), SectorCount(1), token)
        == bytes((1,)) * 96
    )
