"""Small peak windows aligned to the audio consumed by the output device."""

from collections import deque

from openaudiocopy_kernels import pcm_minmax

WINDOW_FRAMES = 441


class PlaybackLevels:
    def __init__(self) -> None:
        self._windows: deque[tuple[int, int, int]] = deque()
        self._position = 0
        self._last = (0, 0)

    def append(self, pcm: bytes, first: int) -> None:
        for offset in range(0, len(pcm), WINDOW_FRAMES * 4):
            block = pcm[offset : offset + WINDOW_FRAMES * 4]
            low_left, high_left, low_right, high_right = pcm_minmax(block)
            self._windows.append(
                (
                    first + offset // 4,
                    max(abs(low_left), abs(high_left)),
                    max(abs(low_right), abs(high_right)),
                )
            )

    def at(self, position: int) -> tuple[int, int]:
        if position <= self._position:
            return self._last

        left = right = 0
        while self._windows and self._windows[0][0] < position:
            _, peak_left, peak_right = self._windows.popleft()
            left, right = max(left, peak_left), max(right, peak_right)
        self._position = position
        self._last = left, right
        return self._last
