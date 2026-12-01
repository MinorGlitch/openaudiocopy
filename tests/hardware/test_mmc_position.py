"""Command bytes and native position semantics from the MMC response format."""

import pytest
from support.native_harness import position_response

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.devices.hardware import mmc_position as mmc


def test_position_commands_have_exact_binary_cdb_fields() -> None:
    assert mmc.seek_command(SectorAddress(0x01020304)) == bytes.fromhex(
        "2b 00 01 02 03 04 00 00 00 00"
    )
    assert mmc.play_command(SectorAddress(900), SectorAddress(950)) == bytes.fromhex(
        "a5 00 00 00 03 84 00 00 00 32 00 00"
    )
    assert mmc.position_command() == bytes.fromhex("42 00 40 01 00 00 00 00 10 00")
    assert mmc.stop_command() == bytes.fromhex("4e 00 00 00 00 00 00 00 00 00")


def test_current_position_uses_binary_numbers_and_normalizes_relative_lba() -> None:
    result = mmc.decode_current_position(position_response(-20, -35, index=0))
    assert result.position.track == 12  # 0x0c is binary, not invalid BCD.
    assert result.position.absolute == -20 and result.position.relative == 35
    assert result.position.kind == TrackKind.AUDIO
    raw = bytearray(position_response(track=0xAA, index=12))
    raw[5] = 0x14
    result = mmc.decode_current_position(bytes(raw))
    assert result.position.index == 12 and result.position.kind == TrackKind.DATA


@pytest.mark.parametrize(
    ("offset", "value"),
    [(0, 1), (1, 0xFF), (3, 11), (4, 2), (5, 0x21), (6, 0), (6, 100), (7, 100)],
)
def test_invalid_current_position_headers_are_rejected(offset: int, value: int) -> None:
    response = bytearray(position_response())
    response[offset] = value
    with pytest.raises(DeviceError) as caught:
        mmc.decode_current_position(bytes(response))
    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize("size", [0, 4, 15, 17])
def test_current_position_requires_complete_response(size: int) -> None:
    with pytest.raises(DeviceError):
        mmc.decode_current_position(
            position_response()[:size] + bytes(max(0, size - 16))
        )


@pytest.mark.parametrize(("index", "relative"), [(0, 5), (1, -5)])
def test_relative_position_sign_matches_index(index: int, relative: int) -> None:
    with pytest.raises(DeviceError):
        mmc.decode_current_position(position_response(index=index, relative=relative))


@pytest.mark.parametrize("status", [0, 0x11, 0x12, 0x13, 0x14, 0x15])
def test_method_b_preserves_reported_coordinate_independently_of_audio_status(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
) -> None:
    monkeypatch.setattr(mmc, "POSITION_POLL_SECONDS", 0)
    calls: list[bytes] = []

    def command(cdb: bytes, capacity: int, cancel: CancellationToken) -> bytes:
        cancel.check()
        calls.append(cdb)
        return position_response(897, status=status) if capacity else b""

    results = mmc.position_samples(
        command, SectorAddress(900), SectorAddress(950), CancellationToken(), play=False
    )
    assert len(results) == mmc.SEEK_POSITION_POLLS
    assert all(result.absolute == 897 for result in results)
    assert [item[0] for item in calls] == [0x2B, *([0x42] * mmc.SEEK_POSITION_POLLS)]


def test_decoder_keeps_playback_error_separate_from_position_data() -> None:
    response = mmc.decode_current_position(position_response(897, status=0x14))
    ordinary = mmc.decode_current_position(position_response(897))

    assert response.audio_status == 0x14
    assert response.position == ordinary.position


def test_previous_playback_error_does_not_bypass_position_validation() -> None:
    with pytest.raises(DeviceError) as caught:
        mmc.decode_current_position(position_response(relative=-1, status=0x14))

    assert caught.value.code == DeviceErrorCode.INVALID_RESPONSE


def test_method_c_preserves_motion_and_conflicts_then_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mmc, "POSITION_POLL_SECONDS", 0)
    values = iter((900, 900, 899, 902, 949))
    calls: list[int] = []

    def command(cdb: bytes, capacity: int, cancel: CancellationToken) -> bytes:
        cancel.check()
        calls.append(cdb[0])
        if not capacity:
            return b""
        value = next(values, 949)
        return position_response(value, status=0x13 if value == 949 else 0x11)

    samples = mmc.position_samples(
        command, SectorAddress(900), SectorAddress(950), CancellationToken(), play=True
    )
    assert [item.absolute for item in samples[:5]] == [900, 900, 899, 902, 949]
    assert all(item.absolute == 949 for item in samples[5:])
    assert len(samples) == mmc.POSITION_POLLS
    assert calls == [0xA5, *([0x42] * mmc.POSITION_POLLS), 0x4E]


def test_method_c_stalled_head_has_a_fixed_poll_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mmc, "POSITION_POLL_SECONDS", 0)
    calls: list[int] = []

    def command(cdb: bytes, capacity: int, cancel: CancellationToken) -> bytes:
        calls.append(cdb[0])
        return position_response() if capacity else b""

    samples = mmc.position_samples(
        command, SectorAddress(900), SectorAddress(950), CancellationToken(), play=True
    )
    assert len(samples) == mmc.POSITION_POLLS and calls[-1] == 0x4E


@pytest.mark.parametrize("cancel_on", [0xA5, 0x42])
def test_play_cleanup_uses_an_independent_token(cancel_on: int) -> None:
    token = CancellationToken()
    calls: list[int] = []

    def command(cdb: bytes, capacity: int, cancel: CancellationToken) -> bytes:
        calls.append(cdb[0])
        if cdb[0] == cancel_on:
            token.cancel()
        if cdb[0] == 0x4E:
            assert cancel is not token and not cancel.cancelled
        cancel.check()
        return position_response() if capacity else b""

    with pytest.raises(JobCancelled):
        mmc.position_samples(
            command, SectorAddress(900), SectorAddress(950), token, play=True
        )
    assert calls[-1] == 0x4E


def test_play_error_still_stops_and_is_not_masked_by_cleanup() -> None:
    def command(cdb: bytes, capacity: int, cancel: CancellationToken) -> bytes:
        if cdb[0] == 0x4E:
            raise DeviceError(DeviceErrorCode.DISCONNECTED, "gone")
        return position_response(status=0x14) if capacity else b""

    with pytest.raises(DeviceError) as caught:
        mmc.position_samples(
            command,
            SectorAddress(900),
            SectorAddress(950),
            CancellationToken(),
            play=True,
        )
    assert caught.value.code == DeviceErrorCode.READ_FAILED
    assert "Stopping drive playback" in caught.value.__notes__[0]


def test_play_cleanup_failure_prevents_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mmc, "POSITION_POLL_SECONDS", 0)

    def command(cdb: bytes, capacity: int, cancel: CancellationToken) -> bytes:
        if cdb[0] == 0x4E:
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Cannot stop")
        return position_response(949, status=0x13) if capacity else b""

    with pytest.raises(DeviceError, match="Cannot stop"):
        mmc.position_samples(
            command,
            SectorAddress(900),
            SectorAddress(950),
            CancellationToken(),
            play=True,
        )


@pytest.mark.parametrize("play", [False, True])
def test_position_collection_checks_deadline_between_native_commands(
    monkeypatch: pytest.MonkeyPatch,
    play: bool,
) -> None:
    times = iter((0.0, 3.0))
    monkeypatch.setattr(mmc.time, "monotonic", lambda: next(times))
    calls: list[int] = []

    def command(cdb: bytes, capacity: int, cancel: CancellationToken) -> bytes:
        calls.append(cdb[0])
        return position_response(900) if capacity else b""

    samples = mmc.position_samples(
        command,
        SectorAddress(900),
        SectorAddress(950),
        CancellationToken(),
        play=play,
    )
    assert len(samples) == 1
    assert calls == ([0xA5, 0x42, 0x4E] if play else [0x2B, 0x42])


def test_seek_polling_cancellation_does_not_reseek_or_start_playback() -> None:
    token = CancellationToken()
    calls = []

    def command(cdb: bytes, capacity: int, cancel: CancellationToken) -> bytes:
        calls.append(cdb[0])
        if capacity:
            token.cancel()
            return position_response()
        return b""

    with pytest.raises(JobCancelled):
        mmc.position_samples(
            command, SectorAddress(900), SectorAddress(950), token, play=False
        )
    assert calls == [0x2B, 0x42]


@pytest.mark.parametrize("adr", [2, 3])
@pytest.mark.parametrize("play", [False, True])
def test_a_poll_answered_from_a_catalog_or_isrc_frame_is_left_out(
    monkeypatch: pytest.MonkeyPatch, adr: int, play: bool
) -> None:
    monkeypatch.setattr(mmc, "POSITION_POLL_SECONDS", 0)
    polls = 0

    def command(cdb: bytes, capacity: int, cancel: CancellationToken) -> bytes:
        nonlocal polls
        cancel.check()
        if not capacity:
            return b""
        polls += 1
        response = bytearray(position_response(897))
        if polls % 2:
            # Such a frame carries no address; the other fields mean nothing.
            response[5] = adr << 4
            response[6] = 0
        return bytes(response)

    samples = mmc.position_samples(
        command, SectorAddress(900), SectorAddress(950), CancellationToken(), play=play
    )

    # The search goes on with the polls that reported a position.
    assert polls > 1
    assert len(samples) == polls // 2
    assert all(sample.absolute == 897 for sample in samples)
