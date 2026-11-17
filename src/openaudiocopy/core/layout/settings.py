"""User choices and finite work limits for the three retrieval methods."""

from dataclasses import dataclass
from enum import StrEnum

from .interfaces import DiscoveryPolicy


class GapMethod(StrEnum):
    AUTO = "auto"
    A = "a"
    B = "b"
    C = "c"


class GapAccuracy(StrEnum):
    INACCURATE = "inaccurate"
    ACCURATE = "accurate"
    SECURE = "secure"


@dataclass(frozen=True, slots=True)
class GapSettings:
    method: GapMethod = GapMethod.AUTO
    accuracy: GapAccuracy = GapAccuracy.ACCURATE

    def __post_init__(self) -> None:
        if not isinstance(self.method, GapMethod) or not isinstance(
            self.accuracy, GapAccuracy
        ):
            raise ValueError("Invalid gap detection settings")

    def policy(self) -> DiscoveryPolicy:
        if self.accuracy == GapAccuracy.INACCURATE:
            return DiscoveryPolicy(
                attempts_per_sector=1,
                max_queries=1200,
                timeout_seconds=60,
                confirmations=1,
            )
        if self.accuracy == GapAccuracy.SECURE:
            return DiscoveryPolicy(
                attempts_per_sector=5,
                max_queries=24000,
                timeout_seconds=300,
                confirmations=3,
                boundary_repetitions=3,
            )
        return DiscoveryPolicy()
