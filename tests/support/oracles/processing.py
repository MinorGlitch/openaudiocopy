"""Reference fades, normalisation and trimming computed independently."""

import math
import struct

from openaudiocopy.core.models.normalization import NormalizationSettings


def reference_fade(pcm: bytes, fade_in: int, fade_out: int) -> bytes:
    """Independent scalar reference; fixture products fit float exactly."""
    result = bytearray()
    count = len(pcm) // 4
    for position, stereo in enumerate(struct.iter_unpack("<hh", pcm)):
        words = []
        for sample in stereo:
            if fade_out and position > count - fade_out:
                sample = math.trunc(sample * (count - position) / fade_out)
            if position < fade_in:
                sample = math.trunc(sample * position / fade_in)
            words.append(sample)
        result.extend(struct.pack("<hh", *words))
    return bytes(result)


NORMALIZE = NormalizationSettings(enabled=True)


def reference_normalize(
    source: bytes, rendered: bytes | None = None, target: int = 98
) -> bytes:
    """Independent scalar gain calculation using the true source peak."""
    words = struct.unpack(f"<{len(source) // 2}h", source)
    peak = max(map(abs, words))
    rendered = source if rendered is None else rendered
    if peak == 0 or 27851 <= peak <= 32439:
        return rendered
    words = struct.unpack(f"<{len(rendered) // 2}h", rendered)
    return struct.pack(
        f"<{len(words)}h",
        *(
            max(-32768, min(32767, math.trunc(word * (target * 32767 // 100) / peak)))
            for word in words
        ),
    )


ZERO = bytes(2352)


def reference_trim(pcm: bytes) -> tuple[bytes, int, int]:
    first, end = 0, len(pcm)
    # Whole logical sectors, with an incomplete final window always retained.
    while first + 2352 <= end and pcm[first : first + 2352] == ZERO:
        first += 2352
    if len(pcm) % 2352 == 0:
        while end - 2352 >= first and pcm[end - 2352 : end] == ZERO:
            end -= 2352
    return pcm[first:end], first // 4, (len(pcm) - end) // 4
