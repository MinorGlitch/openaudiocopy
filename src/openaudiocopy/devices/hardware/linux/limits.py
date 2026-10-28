"""Bound SG_IO requests by the block queue's transfer and scatter/gather limits."""

import mmap
from pathlib import Path

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode


def transfer_limit(device: Path) -> int:
    try:
        queue = device / "queue"
        maximum = int((queue / "max_hw_sectors_kb").read_text().strip()) * 1024
        segments = int((queue / "max_segments").read_text().strip())
        segment_size = int((queue / "max_segment_size").read_text().strip())
    except OSError as error:
        raise DeviceError(
            DeviceErrorCode.UNSUPPORTED, "Cannot read optical adapter transfer limits"
        ) from error
    except ValueError as error:
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Invalid optical adapter transfer limits"
        ) from error

    if min(maximum, segments, segment_size) <= 0:
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Invalid optical adapter transfer limits"
        )

    # Receive buffers are page-aligned. Each physical page can be discontinuous;
    # a page split across several segments consumes its own final short segment.
    pieces_per_page = (mmap.PAGESIZE + segment_size - 1) // segment_size
    pages, remaining = divmod(segments, pieces_per_page)
    mapped_bytes = pages * mmap.PAGESIZE + remaining * segment_size
    return min(maximum, mapped_bytes)
