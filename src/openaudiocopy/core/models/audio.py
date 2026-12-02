"""Audio-selection policies shared by planning, extraction and presentation."""

from enum import StrEnum


class GapPolicy(StrEnum):
    LEAVE_OUT = "leave-out"
    PREVIOUS = "append-to-previous"
    NEXT = "append-to-next"


class MissingSamples(StrEnum):
    """What becomes of samples that offset correction needs but cannot read."""

    # Refuse the read. Used where a caller needs every requested sample.
    ERROR = "error"
    PAD_SILENCE = "pad-silence"
    # Extraction leaves them out, so the file is shorter, as EAC does when it
    # does not fill missing offset samples with silence.
    OMIT = "omit"
