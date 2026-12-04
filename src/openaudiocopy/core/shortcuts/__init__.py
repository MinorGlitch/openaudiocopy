"""Keyboard shortcuts: commands, their defaults per system, and saved changes."""

from .assignments import (
    DEFAULT,
    Assignments,
    Conflict,
    assignments,
    check_shortcuts,
    conflicts,
    default_keys,
    saved_keys,
    saved_value,
)
from .catalog import (
    BY_KEY,
    COMMANDS,
    SCOPE_TITLES,
    Scope,
    ShortcutCommand,
    scope_commands,
)
from .keys import canonical_key, format_keys, parse_keys
from .platforms import Platform, current_platform, reserved_reason

__all__ = [
    "BY_KEY",
    "COMMANDS",
    "DEFAULT",
    "SCOPE_TITLES",
    "Assignments",
    "Conflict",
    "Platform",
    "Scope",
    "ShortcutCommand",
    "assignments",
    "canonical_key",
    "check_shortcuts",
    "conflicts",
    "current_platform",
    "default_keys",
    "format_keys",
    "parse_keys",
    "reserved_reason",
    "saved_keys",
    "saved_value",
    "scope_commands",
]
