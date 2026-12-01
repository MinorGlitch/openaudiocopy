"""Random-access, bounded-memory PCM shared by device reads and fixture generation."""

import math
import struct
from functools import lru_cache

from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackKind
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition


@lru_cache(maxsize=12)
def _phrase(number: int) -> bytes:
    # One second of quiet stereo chords. The prime phrase length avoids sector-
    # periodic audio, which would make otherwise distinct alignment shifts equal.
    length = 44117
    pitches = (131, 165, 196, 220, 262, 294, 330, 349, 392, 440, 494, 523)
    root = pitches[(number - 1) % len(pitches)]
    return b"".join(
        struct.pack(
            "<hh",
            round(
                2800 * math.sin(2 * math.pi * root * i / length)
                + 900 * math.sin(2 * math.pi * (root + 73) * i / length)
            ),
            round(
                2500 * math.sin(2 * math.pi * root * i / length + 0.3)
                + 800 * math.sin(2 * math.pi * (root + 109) * i / length)
            ),
        )
        for i in range(length)
    )


class AlbumPcm:
    def __init__(self, layout: DiscLayout, *, hidden_audio: bool = False) -> None:
        self.layout = layout
        self.hidden_audio = hidden_audio
        self._audio = tuple(t for t in layout.tracks if t.kind == TrackKind.AUDIO)
        self._regions = tuple(
            (track, track.start * 588, self._program_end(track) * 588)
            for track in self._audio
        )

    def _program_end(self, track: DiscTrack) -> int:
        """A track's audio stops where the pregap of the track after it begins.

        The audio-coded part of a data track's pregap is silence, like the
        pregap of an audio track.
        """
        position = self.layout.tracks.index(track)
        if position + 1 == len(self.layout.tracks):
            return track.end

        following = self.layout.tracks[position + 1]
        return min(track.end, following.pregap_start)

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        if count < 0:
            raise ValueError("Negative audio length")
        end = start + count
        result = bytearray(count * 4)
        for track, first, last in self._regions:
            lo = max(start, first)
            hi = min(end, last)
            if lo >= hi:
                continue
            phrase = _phrase(track.number)
            offset = ((lo - track.start * 588) * 4) % len(phrase)
            size = (hi - lo) * 4
            repeated = phrase * ((offset + size + len(phrase) - 1) // len(phrase))
            result[(lo - start) * 4 : (hi - start) * 4] = repeated[
                offset : offset + size
            ]
        if self.hidden_audio:
            # HTOA is outside the program-area checksum window.
            # Keep all frozen AR/CTDB responses valid for the unchanged program.
            first = self._audio[0]
            lo = max(start, first.pregap_start * 588 + 44100)
            hi = min(end, first.start * 588 - 44100)
            if lo < hi:
                phrase = _phrase(first.number)
                offset = lo * 4 % len(phrase)
                size = (hi - lo) * 4
                repeated = phrase * ((offset + size + len(phrase) - 1) // len(phrase))
                result[(lo - start) * 4 : (hi - start) * 4] = repeated[
                    offset : offset + size
                ]
        return bytes(result)
