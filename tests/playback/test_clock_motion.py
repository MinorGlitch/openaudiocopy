"""Close zoom must not turn native counter periods into cursor speed changes."""

from types import SimpleNamespace

import pytest

from openaudiocopy.playback.output_status import LatestOutputStatus


@pytest.mark.parametrize("counter_rate", (44055.9, 44100.0, 44144.1))
def test_periodic_counter_updates_do_not_make_cursor_pause_and_jump(
    monkeypatch: pytest.MonkeyPatch,
    counter_rate: float,
) -> None:
    now = [0.0]
    monkeypatch.setattr(
        "openaudiocopy.playback.output_status.time",
        SimpleNamespace(monotonic=lambda: now[0]),
    )
    status = LatestOutputStatus()
    status.update(0, 22050, False)
    poll = 1
    positions = [0]
    for draw in range(1, 1801):
        display_time = draw / 60
        while (poll / 100 + (poll % 3 - 1) * 0.001) <= display_time:
            now[0] = poll / 100 + (poll % 3 - 1) * 0.001
            consumed = int(now[0] * counter_rate) // 512 * 512
            status.update(consumed, consumed + 22050, False)
            poll += 1
        now[0] = display_time
        positions.append(status.read().position(now[0]))

    speeds = [(b - a) / 735 for a, b in zip(positions[:-1], positions[1:], strict=True)]
    assert min(speeds) >= 0.975
    assert max(speeds) <= 1.025
    assert abs(positions[-1] - 30 * counter_rate) <= 1024


def test_display_stops_at_available_audio_and_reanchors_after_starvation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [10.0]
    monkeypatch.setattr(
        "openaudiocopy.playback.output_status.time",
        SimpleNamespace(monotonic=lambda: now[0]),
    )
    status = LatestOutputStatus()
    status.update(0, 4410, False)
    now[0] = 11.0
    assert status.read().position(now[0]) == 4410
    status.update(4410, 4410, True)
    now[0] = 15.0
    assert status.read().position(now[0]) == 4410
    status.update(4410, 8820, False)
    assert status.read().position(now[0]) == 4410
    now[0] += 0.05
    assert status.read().position(now[0]) == pytest.approx(6615, abs=1)
