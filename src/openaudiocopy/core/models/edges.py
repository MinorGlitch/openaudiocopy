"""Observed disc-edge readability, distinct from secure-read confidence."""

from dataclasses import dataclass
from enum import StrEnum

from .units import SampleRange


class DiscEdge(StrEnum):
    LEAD_IN = "lead_in"
    LEAD_OUT = "lead_out"


class EdgeStatus(StrEnum):
    READABLE = "readable"
    UNSUPPORTED = "unsupported"
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True, slots=True)
class EdgeObservation:
    edge: DiscEdge
    requested: SampleRange
    readable: SampleRange | None
    status: EdgeStatus
    detail: str = ""
