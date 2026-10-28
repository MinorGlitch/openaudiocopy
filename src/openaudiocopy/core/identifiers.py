"""Disc identifiers shared by metadata, naming and verification consumers."""

from openaudiocopy.core.models.disc import DiscLayout


def cddb_id(layout: DiscLayout) -> int:
    """Use the full TOC, including data tracks, with the standard 150-sector bias."""
    starts = [int(track.start) for track in layout.tracks]
    if any(not 0 <= value <= 0xFFFFFFFF - 150 for value in (*starts, layout.lead_out)):
        raise ValueError("CDDB TOC addresses are outside the supported CD range")

    absolute_seconds = [(start + 150) // 75 for start in starts]
    digit_sum = sum(
        sum(int(digit) for digit in str(seconds)) for seconds in absolute_seconds
    )
    duration = (layout.lead_out + 150) // 75 - absolute_seconds[0]
    return ((digit_sum % 255) << 24 | duration << 8 | len(starts)) & 0xFFFFFFFF
