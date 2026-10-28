"""Lookup outcomes shared by verification services, independent of their formats."""

from enum import StrEnum


class LookupStatus(StrEnum):
    AVAILABLE = "available"
    ABSENT = "absent"
    UNAVAILABLE = "unavailable"
    INVALID = "invalid"
