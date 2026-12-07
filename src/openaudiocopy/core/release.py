"""OpenAudioCopy's version and how a release names itself.

The version comes from one place, the root pyproject.toml, through the
installed package's metadata. Logs, manifests, tags, user agents and the title
bar all read it here.
"""

from datetime import date
from functools import cache
from importlib import metadata

from packaging.version import Version

# English month names, independent of the locale, as EAC writes them.
MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
PRE_RELEASES = {"a": "alpha", "b": "beta", "rc": "rc"}


@cache
def installed_version() -> str:
    """The installed version as written in pyproject.toml, such as 0.1.0b1."""
    return metadata.version("openaudiocopy")


def user_agent(detail: str | None = None) -> str:
    """The HTTP user agent, with an optional contact or system in brackets."""
    agent = f"OpenAudioCopy/{installed_version()}"
    return f"{agent} ({detail})" if detail else agent


def release_name(version: str) -> str:
    """The version as people read it: 0.1.0b1 is 0.1.0beta-1."""
    parsed = Version(version)
    name = parsed.base_version
    if parsed.pre is not None:
        stage, number = parsed.pre
        name += f"{PRE_RELEASES[stage]}-{number}"
    if parsed.post is not None:
        name += f".post{parsed.post}"
    if parsed.dev is not None:
        name += f".dev{parsed.dev}"
    return name


def long_date(day: date) -> str:
    """A date such as 10 November 2026."""
    return f"{day.day} {MONTHS[day.month - 1]} {day.year}"


def release_title(program: str, version: str, built: date | None) -> str:
    """The title bar text, such as OpenAudioCopy v0.1.0beta-1 10 November 2026.

    A program run from a source checkout has no build date.
    """
    when = long_date(built) if built is not None else "development build"
    return f"{program} v{release_name(version)} {when}"
