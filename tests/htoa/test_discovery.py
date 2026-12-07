"""Negative Q coverage must extend, never erase, the usable first pregap."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.first_pregap import discover_first_pregap
from openaudiocopy.core.layout.interfaces import DiscoveryPolicy
from openaudiocopy.core.models.disc import TrackIndex
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.demo.catalog import album_by_key
from openaudiocopy.demo.disc_format import catalog_subchannel, subchannel


class Positions:
    def __init__(self) -> None:
        self.layout = album_by_key("quick").layout
        first = self.layout.tracks[0]
        self.authored = replace(
            self.layout,
            tracks=(
                replace(
                    first,
                    indices=(TrackIndex(0, SectorAddress(-150)), *first.indices[1:]),
                ),
                *self.layout.tracks[1:],
            ),
        )
        self.calls: list[int] = []
        self.stop = -151
        self.code = DeviceErrorCode.UNSUPPORTED
        self.stale = False
        self.bad_crc = False
        self.catalog_frames: set[int] = set()

    def read_subchannel(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> bytes:
        cancel.check()
        assert count == 1
        self.calls.append(start)
        if start <= self.stop:
            raise DeviceError(self.code, "Unavailable earlier position")
        if start in self.catalog_frames:
            return catalog_subchannel(start)
        raw = subchannel(self.authored, start + 1 if self.stale else start)
        if self.bad_crc:
            raw = bytes([raw[0] ^ 64]) + raw[1:]
        return raw


def test_negative_extension_is_contiguous_confirmed_and_does_not_change_toc() -> None:
    source = Positions()
    result = discover_first_pregap(source, CancellationToken())
    assert result.layout.tracks[0].pregap_start == -150
    assert result.reached_limit and not result.reason
    assert result.layout.toc_hash == source.layout.toc_hash
    assert [t.start for t in result.layout.tracks] == [
        t.start for t in source.layout.tracks
    ]
    assert source.calls == [p for p in range(-1, -151, -1) for _ in range(2)]


@pytest.mark.parametrize("stop", [-1, -76])
@pytest.mark.parametrize(
    "code",
    [
        DeviceErrorCode.UNSUPPORTED,
        DeviceErrorCode.OUT_OF_RANGE,
        DeviceErrorCode.READ_FAILED,
        DeviceErrorCode.TIMEOUT,
    ],
)
def test_unavailable_prefix_preserves_confirmed_portion(
    stop: int, code: DeviceErrorCode
) -> None:
    source = Positions()
    source.stop, source.code = stop, code
    result = discover_first_pregap(source, CancellationToken())
    assert result.layout.tracks[0].pregap_start == stop + 1
    assert not result.reached_limit and result.reason


def test_catalog_frames_inside_the_pregap_do_not_end_it() -> None:
    # A real drive returned a catalog frame at -49 and an ISRC frame at -46.
    source = Positions()
    source.catalog_frames = {-46, -49}
    result = discover_first_pregap(source, CancellationToken())
    assert result.layout.tracks[0].pregap_start == -150
    assert result.reached_limit and not result.reason


def test_a_catalog_frame_at_the_limit_leaves_it_unconfirmed() -> None:
    source = Positions()
    source.catalog_frames = {-150}
    result = discover_first_pregap(source, CancellationToken())
    assert result.layout.tracks[0].pregap_start == -149
    assert not result.reached_limit
    assert result.reason == "Sector -150 holds no position frame"


@pytest.mark.parametrize("problem", ["stale", "bad_crc"])
def test_bad_positions_do_not_extend_the_gap(problem: str) -> None:
    source = Positions()
    setattr(source, problem, True)
    result = discover_first_pregap(source, CancellationToken())
    assert result.layout == source.layout
    assert result.reason


@pytest.mark.parametrize(
    "code",
    [
        DeviceErrorCode.MEDIA_CHANGED,
        DeviceErrorCode.PERMISSION_DENIED,
        DeviceErrorCode.INVALID_RESPONSE,
    ],
)
def test_session_failures_are_not_reported_as_an_unreadable_prefix(
    code: DeviceErrorCode,
) -> None:
    source = Positions()
    source.stop, source.code = -5, code
    with pytest.raises(DeviceError) as caught:
        discover_first_pregap(source, CancellationToken())
    assert caught.value.code == code


def test_work_limit_and_cancellation() -> None:
    source = Positions()
    result = discover_first_pregap(
        source, CancellationToken(), policy=DiscoveryPolicy(max_queries=3)
    )
    assert result.layout.tracks[0].pregap_start == -1
    assert result.reason
    token = CancellationToken()
    with pytest.raises(JobCancelled):
        discover_first_pregap(source, token, progress=lambda _: token.cancel())
