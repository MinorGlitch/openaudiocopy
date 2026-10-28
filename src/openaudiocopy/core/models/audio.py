"""Audio-selection policies shared by planning, extraction and presentation."""

from enum import StrEnum


class GapPolicy(StrEnum):
    LEAVE_OUT = "leave-out"
    PREVIOUS = "append-to-previous"
    NEXT = "append-to-next"


class MissingSamples(StrEnum):
    ERROR = "error"
    PAD_SILENCE = "pad-silence"
