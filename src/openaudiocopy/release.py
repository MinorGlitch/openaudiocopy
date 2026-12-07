"""This installation's version and, for a packaged build, the day it was built.

scripts/build_installers.py writes build-info.json beside this module when it
packages a program. A source checkout has no such file.
"""

import json
from datetime import date
from functools import cache
from pathlib import Path

from openaudiocopy.core.release import installed_version, release_title

BUILD_INFO = Path(__file__).with_name("build-info.json")


@cache
def build_date() -> date | None:
    try:
        record = json.loads(BUILD_INFO.read_text(encoding="utf-8"))
        return date.fromisoformat(record["date"])
    except OSError, ValueError, KeyError, TypeError:
        return None


def title(program: str = "OpenAudioCopy") -> str:
    return release_title(program, installed_version(), build_date())
