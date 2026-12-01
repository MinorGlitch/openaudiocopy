"""Independent disc geometry exercised through each retrieval strategy."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.detection import detect_layout
from openaudiocopy.core.layout.settings import GapAccuracy, GapMethod, GapSettings
from openaudiocopy.core.layout.subchannel import QPosition, decode_position
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .fakes import QDisc, example


class MethodDisc(QDisc):
    subchannel_batch_size = 25

    def __init__(self, truth: DiscLayout | None = None) -> None:
        super().__init__(truth or example())
        self.supported = {GapMethod.A, GapMethod.B, GapMethod.C}
        self.calls: list[tuple[GapMethod, int, int]] = []
        self.reported_shift = 0
        self.raw_delay = 0

    def read_subchannel(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> bytes:
        cancel.check()
        self.calls.append((GapMethod.A, start, start + count))
        if GapMethod.A not in self.supported:
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "A unavailable")
        packets = []
        for requested in range(start, start + count):
            address = requested - self.raw_delay
            if address < 0 or address >= self.truth.lead_out:
                packets.append(bytes(96))
            else:
                packets.append(self.filter(requested, self.packet(address)))
        return b"".join(packets)

    def read_position_samples(
        self,
        start: SectorAddress,
        end: SectorAddress,
        cancel: CancellationToken,
        *,
        play: bool,
    ) -> tuple[QPosition, ...]:
        cancel.check()
        method = GapMethod.C if play else GapMethod.B
        self.calls.append((method, start, end))
        if method not in self.supported:
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Method unavailable")
        samples = []
        for address in range(start, end if play else start + 1):
            position = decode_position(self.packet(address))
            assert position is not None
            samples.append(
                replace(position, absolute=SectorAddress(address + self.reported_shift))
            )
        return tuple(samples)


@pytest.mark.parametrize("method", (GapMethod.A, GapMethod.B, GapMethod.C))
@pytest.mark.parametrize("accuracy", tuple(GapAccuracy))
def test_all_methods_and_accuracies_find_authored_geometry(
    method: GapMethod, accuracy: GapAccuracy
) -> None:
    disc = MethodDisc()
    result = detect_layout(
        disc, CancellationToken(), settings=GapSettings(method, accuracy)
    )
    assert result.layout == disc.truth, result.issues
    assert result.method == method.value
    assert {m for m, _, _ in disc.calls} == {method}


@pytest.mark.parametrize("method", (GapMethod.B, GapMethod.C))
@pytest.mark.parametrize("shift", (-2, 7))
def test_reported_coordinates_are_calibrated_without_relabeling_requests(
    method: GapMethod, shift: int
) -> None:
    disc = MethodDisc()
    disc.reported_shift = shift
    result = detect_layout(disc, CancellationToken(), settings=GapSettings(method))
    assert result.layout == disc.truth, result.issues
    assert all(
        start >= 0 and end <= disc.truth.lead_out for _, start, end in disc.calls
    )


def test_delayed_raw_q_calibrates_requested_coordinate_for_gaps() -> None:
    disc = MethodDisc()
    disc.raw_delay = 3
    result = detect_layout(
        disc,
        CancellationToken(),
        settings=GapSettings(GapMethod.A),
        include_indices=False,
    )
    assert result.layout.gaps_known, result.issues
    assert [t.pregap_start for t in result.layout.tracks] == [0, 95]


def test_auto_falls_back_but_manual_override_does_not() -> None:
    disc = MethodDisc()
    disc.supported = {GapMethod.C}
    result = detect_layout(disc, CancellationToken())
    assert result.layout == disc.truth, result.issues
    assert result.method == "c"
    assert [m for m, _, _ in disc.calls[:3]] == [GapMethod.A, GapMethod.B, GapMethod.C]
    with pytest.raises(DeviceError) as caught:
        detect_layout(disc, CancellationToken(), settings=GapSettings(GapMethod.A))
    assert caught.value.code == DeviceErrorCode.UNSUPPORTED


def test_preferred_method_is_revalidated_not_trusted_as_catalog_approval() -> None:
    disc = MethodDisc()
    disc.supported = {GapMethod.A}
    result = detect_layout(disc, CancellationToken(), preferred=GapMethod.B)
    assert result.layout == disc.truth
    assert disc.calls[0][0] == GapMethod.B
    assert result.method == "a"


def test_secure_uses_more_fresh_observations_than_accurate_or_inaccurate() -> None:
    counts = []
    for accuracy in GapAccuracy:
        disc = MethodDisc()
        result = detect_layout(
            disc, CancellationToken(), settings=GapSettings(GapMethod.A, accuracy)
        )
        assert result.complete
        counts.append(len(disc.calls))
    assert counts[0] < counts[1] < counts[2]


def test_cancel_does_not_fall_back_or_publish_partial_geometry() -> None:
    disc = MethodDisc()
    token = CancellationToken()

    def cancel(address: int, raw: bytes) -> bytes:
        token.cancel()
        return raw

    disc.filter = cancel
    with pytest.raises(JobCancelled):
        detect_layout(disc, token)
    assert not disc.layout.gaps_known
    assert len(disc.calls) == 1
