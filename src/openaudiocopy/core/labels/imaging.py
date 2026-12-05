"""Image processing for disc labels: colour adjustment, and finding the disc in
a photo of one."""

import numpy as np
from numpy.typing import NDArray

from .design import SourceCircle

# A photo is searched at about this size: enough for a disc's edge, quick to
# search at every centre.
SEARCH_SIZE = 192
# A disc fills at least half the photo's shorter side, as scans of discs do.
SMALLEST_DISC = 0.25
# Edge pixels voting for the found circle, as a share of its circumference.
# Photos of discs give 0.17 or more; a photo without one about 0.03.
LEAST_SUPPORT = 0.10


def adjust_colours(
    pixels: NDArray[np.uint8], brightness: int, contrast: int, saturation: int
) -> NDArray[np.uint8]:
    """Adjust an RGB or RGBA image; each control runs from -100 to 100.

    Saturation moves colours away from or towards their grey, contrast away
    from or towards mid grey, and brightness shifts every value. Alpha is
    kept.
    """
    if not brightness and not contrast and not saturation:
        return pixels

    rgb = pixels[..., :3].astype(np.float32)
    grey = rgb @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    rgb = grey[..., None] + (rgb - grey[..., None]) * (1 + saturation / 100)
    rgb = (rgb - 128) * ((100 + contrast) / 100) + 128
    rgb += brightness * 1.275

    adjusted = pixels.copy()
    adjusted[..., :3] = np.clip(np.rint(rgb), 0, 255).astype(np.uint8)
    return adjusted


def find_disc(grey: NDArray[np.floating]) -> SourceCircle | None:
    """Find the disc in a greyscale photo of one, or None when there is none.

    The strongest edges vote, along their gradient, for the centres of the
    circles they could lie on; the most supported circle at least a quarter
    of the shorter side across wins.
    """
    height, width = grey.shape
    step = max(1, max(height, width) // SEARCH_SIZE)
    small = _shrunk(grey.astype(np.float32), step)
    rows, columns = small.shape

    gy, gx = np.gradient(small)
    magnitude = np.hypot(gx, gy)
    threshold = np.quantile(magnitude, 0.9)
    if threshold <= 0:
        return None
    ys, xs = np.nonzero(magnitude > threshold)
    ux = gx[ys, xs] / magnitude[ys, xs]
    uy = gy[ys, xs] / magnitude[ys, xs]

    least = max(4, int(min(rows, columns) * SMALLEST_DISC))
    most = max(least + 1, int(min(rows, columns) * 0.55))
    radii = np.arange(least, most)
    votes = np.zeros((len(radii), rows, columns), dtype=np.int32)
    for sign in (1, -1):
        cx = np.rint(xs[None, :] + sign * radii[:, None] * ux[None, :]).astype(int)
        cy = np.rint(ys[None, :] + sign * radii[:, None] * uy[None, :]).astype(int)
        inside = (cx >= 0) & (cx < columns) & (cy >= 0) & (cy < rows)
        index = np.broadcast_to(np.arange(len(radii))[:, None], cx.shape)
        np.add.at(votes, (index[inside], cy[inside], cx[inside]), 1)

    # Rounding scatters one circle's votes over neighbouring centres; count
    # them together. A larger circle has more edge to vote with, so circles
    # are compared by the share of their circumference that voted.
    padded = np.pad(votes, ((0, 0), (1, 1), (1, 1)))
    gathered = sum(
        padded[:, 1 + dy : 1 + dy + rows, 1 + dx : 1 + dx + columns]
        for dy in (-1, 0, 1)
        for dx in (-1, 0, 1)
    )
    support = gathered / (2 * np.pi * radii[:, None, None])
    best = np.unravel_index(int(np.argmax(support)), support.shape)
    if support[best] < LEAST_SUPPORT:
        return None

    radius = (radii[best[0]] + 0.5) * step
    centre_y = (best[1] + 0.5) * step
    centre_x = (best[2] + 0.5) * step
    return SourceCircle(
        x=min(1.0, float(centre_x / width)),
        y=min(1.0, float(centre_y / height)),
        radius=min(1.0, float(radius / width)),
    )


def _shrunk(image: NDArray[np.float32], step: int) -> NDArray[np.float32]:
    """Average blocks of `step` pixels, which also smooths away noise."""
    if step == 1:
        return image
    rows = image.shape[0] // step * step
    columns = image.shape[1] // step * step
    blocks = image[:rows, :columns].reshape(rows // step, step, columns // step, step)
    return blocks.mean(axis=(1, 3))
