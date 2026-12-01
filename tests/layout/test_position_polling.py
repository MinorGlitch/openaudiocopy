"""Seek/play response sequences exercised through MMC collection and discovery."""

import pytest
from support.native_harness import position_response
from support.subchannel import MethodDisc

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.layout.detection import detect_layout
from openaudiocopy.core.layout.settings import GapAccuracy, GapMethod, GapSettings
from openaudiocopy.core.layout.subchannel import QPosition, decode_position
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.devices.hardware import mmc_position as mmc


class PollingDisc(MethodDisc):
    def __init__(
        self, *, stale_first: bool, initial_response: bytes | None = None
    ) -> None:
        super().__init__()
        self.stale_first = stale_first or initial_response is not None
        self.initial_response = initial_response
        self.poll_counts: list[int] = []

    def read_position_samples(
        self,
        start: SectorAddress,
        end: SectorAddress,
        cancel: CancellationToken,
        *,
        play: bool,
    ) -> tuple[QPosition, ...]:
        method = GapMethod.C if play else GapMethod.B
        self.calls.append((method, start, end))
        poll = 0

        def command(cdb: bytes, capacity: int, token: CancellationToken) -> bytes:
            nonlocal poll
            token.check()
            if not capacity:
                return b""

            current = poll
            poll += 1
            if current == 0 and self.initial_response is not None:
                return self.initial_response
            if self.stale_first and current == 0:
                address = 170
            elif play:
                address = min(end - 1, start + current - int(self.stale_first))
            else:
                # Every seek resets the head's alternating response sequence.
                # Odd boundaries are therefore visible only after another poll.
                address = start // 2 * 2 + (current - int(self.stale_first)) % 2

            position = decode_position(self.packet(address))
            assert position is not None
            relative = position.relative
            if position.index == 0:
                relative = -relative
            return position_response(
                address + self.reported_shift,
                relative,
                track=position.track,
                index=position.index,
                status=0x13 if play and address == end - 1 else 0x11,
            )

        samples = mmc.position_samples(command, start, end, cancel, play=play)
        self.poll_counts.append(poll)
        return samples


@pytest.mark.parametrize("method", [GapMethod.B, GapMethod.C])
@pytest.mark.parametrize("accuracy", tuple(GapAccuracy))
@pytest.mark.parametrize("stale_first", [False, True])
def test_polled_boundaries_survive_stale_positions(
    monkeypatch: pytest.MonkeyPatch,
    method: GapMethod,
    accuracy: GapAccuracy,
    stale_first: bool,
) -> None:
    monkeypatch.setattr(mmc, "POSITION_POLL_SECONDS", 0)
    disc = PollingDisc(stale_first=stale_first)

    result = detect_layout(
        disc,
        CancellationToken(),
        settings=GapSettings(method=method, accuracy=accuracy),
    )

    assert result.layout == disc.truth, result.issues
    assert result.method == method.value
    assert all(count > 1 for count in disc.poll_counts)
    assert all(0 <= start < end <= 180 for _, start, end in disc.calls)


@pytest.mark.parametrize("method", [GapMethod.B, GapMethod.C])
@pytest.mark.parametrize("shift", [-290, 290])
def test_stale_first_position_does_not_become_the_coordinate_correction(
    monkeypatch: pytest.MonkeyPatch, method: GapMethod, shift: int
) -> None:
    monkeypatch.setattr(mmc, "POSITION_POLL_SECONDS", 0)
    disc = PollingDisc(stale_first=True)
    disc.reported_shift = shift

    result = detect_layout(
        disc, CancellationToken(), settings=GapSettings(method=method)
    )

    assert result.layout == disc.truth, result.issues
    assert all(0 <= start < end <= 180 for _, start, end in disc.calls)


@pytest.mark.parametrize("accuracy", tuple(GapAccuracy))
def test_method_c_continues_past_previous_playback_completion(
    monkeypatch: pytest.MonkeyPatch, accuracy: GapAccuracy
) -> None:
    monkeypatch.setattr(mmc, "POSITION_POLL_SECONDS", 0)
    disc = PollingDisc(
        stale_first=False,
        initial_response=position_response(170, 70, track=2, index=2, status=0x13),
    )

    result = detect_layout(
        disc, CancellationToken(), settings=GapSettings(GapMethod.C, accuracy)
    )

    assert result.layout == disc.truth, result.issues
    assert all(count > 1 for count in disc.poll_counts)


@pytest.mark.parametrize("method", [GapMethod.B, GapMethod.C])
@pytest.mark.parametrize("accuracy", tuple(GapAccuracy))
@pytest.mark.parametrize("status", [0x11, 0x13])
def test_lead_out_does_not_discard_valid_program_calibration_positions(
    monkeypatch: pytest.MonkeyPatch,
    method: GapMethod,
    accuracy: GapAccuracy,
    status: int,
) -> None:
    monkeypatch.setattr(mmc, "POSITION_POLL_SECONDS", 0)
    disc = PollingDisc(
        stale_first=False,
        initial_response=position_response(180, 0, track=0xAA, status=status),
    )

    result = detect_layout(
        disc, CancellationToken(), settings=GapSettings(method, accuracy)
    )

    assert result.layout == disc.truth, result.issues
    assert all(0 <= start < end <= 180 for _, start, end in disc.calls)


@pytest.mark.parametrize("method", [GapMethod.B, GapMethod.C])
def test_unknown_program_track_still_rejects_calibration(
    monkeypatch: pytest.MonkeyPatch, method: GapMethod
) -> None:
    monkeypatch.setattr(mmc, "POSITION_POLL_SECONDS", 0)
    disc = PollingDisc(
        stale_first=False,
        initial_response=position_response(170, 0, track=99),
    )

    result = detect_layout(disc, CancellationToken(), settings=GapSettings(method))

    assert result.layout == disc.layout
    assert not result.complete
    assert all("track/type differs" in issue.message for issue in result.issues)


@pytest.mark.parametrize("method", [GapMethod.B, GapMethod.C])
def test_lead_out_alone_does_not_establish_a_calibration(method: GapMethod) -> None:
    class LeadOutDisc(MethodDisc):
        def read_position_samples(
            self,
            start: SectorAddress,
            end: SectorAddress,
            cancel: CancellationToken,
            *,
            play: bool,
        ) -> tuple[QPosition, ...]:
            cancel.check()
            return (
                mmc.decode_current_position(
                    position_response(180, 0, track=0xAA, status=0x13)
                ).position,
            )

    disc = LeadOutDisc()
    result = detect_layout(disc, CancellationToken(), settings=GapSettings(method))

    assert result.layout == disc.layout
    assert not result.complete
    assert all("No program-area positions" in issue.message for issue in result.issues)


class PlaybackErrorDisc(MethodDisc):
    """A failed PLAY leaves audio status latched even after STOP and SEEK."""

    def __init__(self) -> None:
        super().__init__()
        self.supported = {GapMethod.B, GapMethod.C}
        self.playback_failed = False
        self.commands: list[int] = []

    def read_position_samples(
        self,
        start: SectorAddress,
        end: SectorAddress,
        cancel: CancellationToken,
        *,
        play: bool,
    ) -> tuple[QPosition, ...]:
        self.calls.append((GapMethod.C if play else GapMethod.B, start, end))

        def command(cdb: bytes, capacity: int, token: CancellationToken) -> bytes:
            token.check()
            self.commands.append(cdb[0])
            if cdb[0] == 0xA5:
                self.playback_failed = True
            if not capacity:
                return b""

            position = decode_position(self.packet(start))
            assert position is not None
            relative = position.relative
            if position.index == 0:
                relative = -relative
            return position_response(
                position.absolute,
                relative,
                track=position.track,
                index=position.index,
                status=0x14 if self.playback_failed else 0x15,
            )

        return mmc.position_samples(command, start, end, cancel, play=play)


@pytest.mark.parametrize("accuracy", tuple(GapAccuracy))
def test_method_b_fallback_after_play_error_matches_method_b_selected_first(
    accuracy: GapAccuracy,
) -> None:
    direct = PlaybackErrorDisc()
    baseline = detect_layout(
        direct, CancellationToken(), settings=GapSettings(GapMethod.B, accuracy)
    )
    assert baseline.layout == direct.truth
    assert not direct.playback_failed

    fallback = PlaybackErrorDisc()
    result = detect_layout(
        fallback,
        CancellationToken(),
        settings=GapSettings(GapMethod.AUTO, accuracy),
        preferred=GapMethod.C,
    )

    assert fallback.playback_failed
    assert result.method == GapMethod.B.value
    assert result.layout == baseline.layout, result.issues
    assert list(dict.fromkeys(method for method, _, _ in fallback.calls)) == [
        GapMethod.C,
        GapMethod.A,
        GapMethod.B,
    ]
    assert fallback.commands.count(0xA5) > 0
    assert fallback.commands.count(0x4E) == fallback.commands.count(0xA5)
