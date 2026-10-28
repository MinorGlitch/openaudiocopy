"""Identifier syntax shared by physical metadata, CUE and native records."""

import re


def valid_catalog(value: str) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9]{13}", value) is not None


def valid_isrc(value: str) -> bool:
    return (
        isinstance(value, str)
        and re.fullmatch(r"[A-Za-z]{2}[A-Za-z0-9]{3}[0-9]{7}", value) is not None
    )
