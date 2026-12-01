"""Independent disc geometry exercised through each retrieval strategy."""

from collections import Counter
from dataclasses import replace

import pytest
from support.subchannel import MethodDisc, QDisc, example, track

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.calibration import calibrate
from openaudiocopy.core.layout.detection import detect_layout
from openaudiocopy.core.layout.interfaces import DiscoveryPolicy, InconclusiveLayout
from openaudiocopy.core.layout.retrieval import Retrieval
from openaudiocopy.core.layout.settings import GapAccuracy, GapMethod, GapSettings
from openaudiocopy.core.layout.subchannel import QPosition, decode_position
from openaudiocopy.core.models.disc import DiscLayout, DiscSession
from openaudiocopy.core.models.units import SectorAddress, SectorCount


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


class ObservedDisc(QDisc):
    subchannel_batch_size = 25

    def __init__(self, truth: DiscLayout | None = None) -> None:
        super().__init__(truth or example())
        self.calls: list[tuple[GapMethod, int, int]] = []
        self.fail_first: DeviceErrorCode | None = None
        self.fail_after: tuple[int, DeviceErrorCode] | None = None
        self.reported_shift = 0
        self.delay = 0
        self.cancel_after: int | None = None
        self.counts: Counter[tuple[GapMethod, int, int]] = Counter()

    def _request(
        self, method: GapMethod, start: int, end: int, cancel: CancellationToken
    ) -> None:
        cancel.check()
        self.calls.append((method, start, end))
        self.counts[(method, start, end)] += 1
        if self.cancel_after is not None and len(self.calls) == self.cancel_after:
            cancel.cancel()
        if self.fail_first is not None and len(self.calls) == 1:
            raise DeviceError(self.fail_first, "Transient first command")
        if self.fail_after is not None and len(self.calls) >= self.fail_after[0]:
            raise DeviceError(self.fail_after[1], "Later command failure")

    def read_subchannel(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> bytes:
        self._request(GapMethod.A, start, start + count, cancel)
        values = []
        for requested in range(start, start + count):
            physical = requested - self.delay
            if physical < 0 or physical >= self.truth.lead_out:
                values.append(bytes(96))
            else:
                values.append(self.filter(requested, self.packet(physical)))
        return b"".join(values)

    def read_position_samples(
        self,
        start: SectorAddress,
        end: SectorAddress,
        cancel: CancellationToken,
        *,
        play: bool,
    ) -> tuple[QPosition, ...]:
        method = GapMethod.C if play else GapMethod.B
        self._request(method, start, end, cancel)
        values = []
        for requested in range(start, end if play else start + 1):
            physical = requested - self.delay
            if physical < 0 or physical >= self.truth.lead_out:
                continue
            position = decode_position(self.packet(physical))
            assert position is not None
            values.append(
                replace(
                    position, absolute=SectorAddress(physical + self.reported_shift)
                )
            )
        return tuple(values)


@pytest.mark.parametrize("method", [GapMethod.A, GapMethod.B, GapMethod.C])
@pytest.mark.parametrize("accuracy", [GapAccuracy.ACCURATE, GapAccuracy.SECURE])
@pytest.mark.parametrize(
    "failure", [DeviceErrorCode.READ_FAILED, DeviceErrorCode.TIMEOUT]
)
def test_first_calibration_command_recovers_within_accuracy_retry_policy(
    method: GapMethod, accuracy: GapAccuracy, failure: DeviceErrorCode
) -> None:
    disc = ObservedDisc()
    disc.fail_first = failure
    result = detect_layout(
        disc, CancellationToken(), settings=GapSettings(method, accuracy)
    )
    assert result.layout == disc.truth, result.issues
    assert result.method == method.value
    assert {called for called, _, _ in disc.calls} == {method}


def test_method_c_retains_usable_zero_anchor_before_unknown_data_pregap() -> None:
    truth = DiscLayout(
        "mixed-mode",
        (
            track(1, 0, 100, (1, 0), (2, 40)),
            track(2, 100, 200, (0, 95), (1, 100)),
            track(3, 200, 300, (0, 190), (1, 200), data=True),
        ),
        SectorAddress(300),
    )
    disc = ObservedDisc(truth)
    result = detect_layout(
        disc,
        CancellationToken(),
        settings=GapSettings(GapMethod.C),
        include_indices=False,
    )
    assert result.layout.tracks[0].pregap_known
    assert result.layout.tracks[0].pregap_start == 0
    assert not result.layout.tracks[1].pregap_known
    assert result.method == GapMethod.C.value
    assert disc.calls
    assert all(0 <= start < end <= 100 for _, start, end in disc.calls)


@pytest.mark.parametrize("method", [GapMethod.B, GapMethod.C])
@pytest.mark.parametrize("shift", [-290, 0, 290])
def test_reported_shift_and_seek_delay_are_distinct_coordinates(
    method: GapMethod, shift: int
) -> None:
    disc = ObservedDisc()
    disc.reported_shift = shift
    disc.delay = 2
    result = detect_layout(
        disc, CancellationToken(), settings=GapSettings(method), include_indices=False
    )
    # A two-sector delayed report cannot expose the last program sector, but
    # every pregap boundary is readable after compensating the seek delay.
    assert result.layout.gaps_known, result.issues
    assert [t.pregap_start for t in result.layout.tracks] == [0, 95]
    assert all(0 <= start < end <= 180 for _, start, end in disc.calls)


@pytest.mark.parametrize("method", [GapMethod.A, GapMethod.B, GapMethod.C])
@pytest.mark.parametrize(
    "failure", [DeviceErrorCode.MEDIA_CHANGED, DeviceErrorCode.CLOSED]
)
def test_media_lifetime_errors_never_become_partial_success(
    method: GapMethod, failure: DeviceErrorCode
) -> None:
    disc = ObservedDisc()
    disc.fail_after = (5, failure)
    with pytest.raises(DeviceError) as caught:
        detect_layout(disc, CancellationToken(), settings=GapSettings(method))
    assert caught.value.code == failure
    assert not disc.layout.gaps_known
    assert {called for called, _, _ in disc.calls} == {method}


@pytest.mark.parametrize("method", [GapMethod.A, GapMethod.B, GapMethod.C])
def test_cancellation_during_calibration_is_terminal(method: GapMethod) -> None:
    disc = ObservedDisc()
    disc.cancel_after = 2
    with pytest.raises(JobCancelled):
        detect_layout(disc, CancellationToken(), settings=GapSettings(method))
    assert len(disc.calls) == 2
    assert not disc.layout.gaps_known


def test_calibration_respects_actual_transport_command_budget() -> None:
    disc = ObservedDisc()
    disc.subchannel_batch_size = 1
    retrieval = Retrieval(
        disc, GapMethod.A, CancellationToken(), DiscoveryPolicy(max_queries=3)
    )
    with pytest.raises(InconclusiveLayout, match="work limit"):
        calibrate(retrieval)
    assert retrieval.queries == 3
    assert len(disc.calls) == 3


def test_session_holes_are_not_queried_or_promoted_to_known_pregaps() -> None:
    truth = DiscLayout(
        "two-sessions",
        (
            track(1, 0, 100, (1, 0), (2, 40)),
            track(2, 1000, 1100, (1, 1000), (2, 1040)),
        ),
        SectorAddress(1100),
        (
            DiscSession(1, 1, 1, SectorAddress(100)),
            DiscSession(2, 2, 2, SectorAddress(1100)),
        ),
    )
    for method in (GapMethod.A, GapMethod.B, GapMethod.C):
        disc = ObservedDisc(truth)
        result = detect_layout(disc, CancellationToken(), settings=GapSettings(method))
        assert result.layout.tracks[0].pregap_known
        assert not result.layout.tracks[1].pregap_known
        assert all(t.indices_complete for t in result.layout.tracks)
        assert all(
            (0 <= start < end <= 100) or (1000 <= start < end <= 1100)
            for _, start, end in disc.calls
        )


def test_secure_boundary_confirmations_are_new_transport_commands() -> None:
    disc = ObservedDisc()
    result = detect_layout(
        disc,
        CancellationToken(),
        settings=GapSettings(GapMethod.B, GapAccuracy.SECURE),
    )
    assert result.layout == disc.truth
    # Both sides of each authored boundary are acquired on three passes,
    # with three observations per pass. Cache hits must not count toward this.
    for address in (0, 24, 25, 59, 60, 94, 95, 139, 140):
        assert disc.counts[(GapMethod.B, address, address + 1)] >= 9


def test_auto_does_not_merge_partial_layouts_from_different_methods() -> None:
    class PartialMethods(ObservedDisc):
        def read_subchannel(
            self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
        ) -> bytes:
            raw = bytearray(super().read_subchannel(start, count, cancel))
            for offset in range(count):
                if start + offset >= 90:
                    raw[offset * 96 : (offset + 1) * 96] = bytes(96)
            return bytes(raw)

        def read_position_samples(
            self,
            start: SectorAddress,
            end: SectorAddress,
            cancel: CancellationToken,
            *,
            play: bool,
        ) -> tuple[QPosition, ...]:
            if play:
                raise DeviceError(DeviceErrorCode.UNSUPPORTED, "C unavailable")
            # Method B cannot see the first sectors of track 1, so it cannot
            # confirm where that track begins.
            if 3 <= start < 8:
                self._request(GapMethod.B, start, end, cancel)
                raise DeviceError(DeviceErrorCode.READ_FAILED, "No Q at the start")
            return super().read_position_samples(start, end, cancel, play=play)

    first = detect_layout(
        PartialMethods(), CancellationToken(), settings=GapSettings(GapMethod.A)
    )
    assert first.layout.tracks[0].pregap_known
    assert not first.layout.tracks[1].pregap_known
    assert first.layout.tracks[0].indices_complete
    second = detect_layout(
        PartialMethods(), CancellationToken(), settings=GapSettings(GapMethod.B)
    )
    assert not second.layout.tracks[0].pregap_known
    assert second.layout.tracks[1].pregap_known

    # Each method resolves one track. The result is one method's own layout,
    # not the two put together.
    result = detect_layout(PartialMethods(), CancellationToken())
    assert result.method == GapMethod.A.value
    assert result.layout == first.layout
    assert not result.complete


def test_calibration_deadline_is_not_reset_by_retrying_another_anchor() -> None:
    disc = ObservedDisc()
    retrieval = Retrieval(
        disc,
        GapMethod.A,
        CancellationToken(),
        DiscoveryPolicy(timeout_seconds=1.0),
        clock=lambda: len(disc.calls) * 0.4,
    )
    with pytest.raises(InconclusiveLayout, match="work limit"):
        calibrate(retrieval)
    assert len(disc.calls) == 3
