"""Names for drive read rates, shared by drive options and detection results."""

# One times the CD rate is 176.4 kB/s; drives round their rates to whole kB/s.
EXACT_CD_RATE_KBPS = 176.4


def speed_multiple(kbps: int) -> str:
    """Name a rate by its multiple of the CD rate, as drives and EAC do."""
    multiple = kbps / EXACT_CD_RATE_KBPS
    nearest = round(multiple)
    # Requests use 176 kB/s for the CD rate and drives report up to 177.
    if nearest and 176 * nearest - 1 <= kbps <= 177 * nearest + 1:
        return f"{nearest}×"

    return f"{multiple:.1f}×"


def speed_label(kbps: int) -> str:
    return f"{speed_multiple(kbps)} ({kbps} kB/s)"
