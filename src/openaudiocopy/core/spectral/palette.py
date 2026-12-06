"""SoX's default dark spectrogram colour progression.

The curve follows make_palette in SoX spectrogram.c, copyright 2008–2009
robs@users.sourceforge.net, LGPL-2.1-or-later. See docs/editor/SPECTROGRAM.md.
"""

import math


def sox_palette(size: int = 251) -> tuple[tuple[int, int, int], ...]:
    if not 2 <= size <= 4096:
        raise ValueError("A spectrogram palette needs 2 to 4096 colours")

    colours = []
    for index in range(size):
        level = index / (size - 1)
        red = math.sin(max(0, min(1, (level - 0.13) / 0.60)) * math.pi / 2)
        green = math.sin(max(0, min(1, (level - 0.60) / 0.31)) * math.pi / 2)
        if level < 0.60:
            blue = 0.5 * math.sin(level / 0.60 * math.pi)
        else:
            blue = max(0, (level - 0.78) / 0.22)
        colours.append(
            (
                min(255, int(0.5 + 255 * red)),
                min(255, int(0.5 + 255 * green)),
                min(255, int(0.5 + 255 * blue)),
            )
        )

    return tuple(colours)
