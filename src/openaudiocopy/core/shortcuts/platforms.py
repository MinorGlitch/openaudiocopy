"""Operating-system conventions that decide default and reserved shortcuts."""

import sys
from dataclasses import dataclass
from enum import StrEnum


class Platform(StrEnum):
    WINDOWS = "windows"
    MACOS = "macos"
    LINUX = "linux"


def current_platform(name: str = sys.platform) -> Platform:
    if name == "darwin":
        return Platform.MACOS
    if name.startswith(("win", "cygwin")):
        return Platform.WINDOWS
    return Platform.LINUX


@dataclass(frozen=True, slots=True)
class Reserved:
    """A shortcut the system or desktop usually takes before the app sees it."""

    reason: str
    # The command that may use it anyway, because it does the same thing.
    allowed: str = ""


# Portable text: on macOS "Ctrl" is the Command key and "Meta" the Control key.
RESERVED: dict[Platform, dict[str, Reserved]] = {
    Platform.WINDOWS: {
        "Alt+Tab": Reserved("Windows uses it to switch windows."),
        "Alt+Esc": Reserved("Windows uses it to switch windows."),
        "Ctrl+Esc": Reserved("Windows uses it to open the Start menu."),
        "Alt+F4": Reserved("Windows uses it to close the window.", allowed="quit"),
        "Ctrl+Alt+Del": Reserved("Windows keeps it for the security screen."),
    },
    Platform.MACOS: {
        "Ctrl+Q": Reserved("macOS uses ⌘Q to quit the app.", allowed="quit"),
        "Ctrl+H": Reserved("macOS uses ⌘H to hide the app."),
        "Ctrl+Alt+H": Reserved("macOS uses ⌥⌘H to hide other apps."),
        "Ctrl+M": Reserved("macOS uses ⌘M to minimise the window."),
        "Ctrl+Tab": Reserved("macOS uses ⌘Tab to switch apps."),
        "Ctrl+Space": Reserved("macOS uses ⌘Space for Spotlight."),
        "Ctrl+`": Reserved("macOS uses ⌘` to switch windows."),
        "Ctrl+Alt+Esc": Reserved("macOS uses ⌥⌘Esc to force apps to quit."),
        "Ctrl+Alt+D": Reserved("macOS uses ⌥⌘D to show or hide the Dock."),
        "Ctrl+Shift+3": Reserved("macOS uses ⇧⌘3 for screenshots."),
        "Ctrl+Shift+4": Reserved("macOS uses ⇧⌘4 for screenshots."),
        "Ctrl+Shift+5": Reserved("macOS uses ⇧⌘5 for screenshots."),
    },
    Platform.LINUX: {
        "Alt+Tab": Reserved("Linux desktops use it to switch windows."),
        "Alt+F4": Reserved("Linux desktops use it to close the window.", "quit"),
        "Alt+F1": Reserved("Many Linux desktops use it to open their menu."),
        "Alt+F2": Reserved("Many Linux desktops use it to run a command."),
        "Alt+F7": Reserved("Many Linux desktops use it to move the window."),
        "Alt+F8": Reserved("Many Linux desktops use it to resize the window."),
        "Ctrl+Alt+Del": Reserved("Linux desktops use it to log out."),
        "Ctrl+Alt+T": Reserved("Some Linux desktops use it to open a terminal."),
        "Ctrl+Alt+Left": Reserved("Linux desktops use it to switch workspaces."),
        "Ctrl+Alt+Right": Reserved("Linux desktops use it to switch workspaces."),
    },
}


def reserved_reason(key: str, command: str, platform: Platform) -> str:
    """Say why a shortcut may never reach the app, or return "" if it will."""
    reserved = RESERVED[platform].get(key)
    if reserved is not None and reserved.allowed != command:
        return reserved.reason
    if key.startswith("Meta+") and platform is Platform.WINDOWS:
        return "Windows keeps most shortcuts with the Windows key."
    return ""
