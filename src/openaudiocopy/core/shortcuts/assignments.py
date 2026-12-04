"""The shortcuts in effect: each command's defaults or the user's own keys."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from .catalog import COMMANDS, SCOPE_TITLES, Scope, ShortcutCommand
from .keys import format_keys, key_of, modifiers_of, parse_keys
from .platforms import Platform

# The saved value of a command that uses its defaults. A saved empty value
# means the user removed every shortcut of the command.
DEFAULT = "default"

type SettingReader = Callable[[str], object]
type Assignments = dict[ShortcutCommand, tuple[str, ...]]


def default_keys(command: ShortcutCommand, platform: Platform) -> tuple[str, ...]:
    if platform is Platform.MACOS and command.macos is not None:
        return command.macos

    keys = command.eac + command.menu + command.oac
    if platform is Platform.MACOS:
        keys = tuple(_mac_key(key) for key in keys)
    return tuple(dict.fromkeys(keys))


def _mac_key(key: str) -> str:
    """Move an Alt shortcut of a typed key onto the Command key.

    On macOS, Option with a letter types a character, such as ¬ for ⌥L, and
    Mac apps put their shortcuts on ⌘. ⌥⌘ keeps them apart from the ⌘
    shortcuts that come from EAC's Ctrl keys.
    """
    modifiers = modifiers_of(key)
    typed = len(key_of(key)) == 1
    if typed and "Alt" in modifiers and not modifiers & {"Ctrl", "Meta"}:
        return f"Ctrl+{key}"
    return key


def saved_keys(
    value: object, command: ShortcutCommand, platform: Platform
) -> tuple[str, ...]:
    """Read a command's saved shortcuts. Unreadable text keeps the defaults."""
    if not isinstance(value, str) or value == DEFAULT:
        return default_keys(command, platform)
    try:
        return parse_keys(value)
    except ValueError:
        return default_keys(command, platform)


def saved_value(
    keys: Iterable[str], command: ShortcutCommand, platform: Platform
) -> str:
    keys = tuple(dict.fromkeys(keys))
    if keys == default_keys(command, platform):
        return DEFAULT
    return format_keys(keys)


def assignments(read: SettingReader, platform: Platform) -> Assignments:
    return {
        command: saved_keys(read(command.setting_key), command, platform)
        for command in COMMANDS
    }


@dataclass(frozen=True, slots=True)
class Conflict:
    scope: Scope
    key: str
    commands: tuple[ShortcutCommand, ...]


def conflicts(assigned: Assignments) -> tuple[Conflict, ...]:
    """Return the keys given to more than one command of the same window."""
    owners: dict[tuple[Scope, str], list[ShortcutCommand]] = {}
    for command, keys in assigned.items():
        for key in keys:
            owners.setdefault((command.scope, key), []).append(command)

    return tuple(
        Conflict(scope, key, tuple(commands))
        for (scope, key), commands in owners.items()
        if len(commands) > 1
    )


def check_shortcuts(
    read: SettingReader,
    platform: Platform,
    describe: Callable[[ShortcutCommand], str] = lambda command: command.name,
) -> None:
    """Refuse shortcuts that give one key to two commands of a window."""
    found = conflicts(assignments(read, platform))
    if not found:
        return

    lines = [
        f"{SCOPE_TITLES[conflict.scope]}: {conflict.key} is given to "
        + " and ".join(describe(command) for command in conflict.commands)
        for conflict in found
    ]
    raise ValueError("Each key can start only one command:\n" + "\n".join(lines))
