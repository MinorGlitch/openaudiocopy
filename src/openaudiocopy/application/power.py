"""Shut down, restart or hibernate the computer after an extraction, as EAC can.

The system's own commands do it; the virtual workspace uses demo/power.py.
"""

import subprocess
import sys
from enum import StrEnum
from typing import Protocol


class PowerAction(StrEnum):
    SHUTDOWN = "shutdown"
    RESTART = "restart"
    HIBERNATE = "hibernate"


# What the extraction window offers, in EAC's words.
OFFERS = {
    PowerAction.SHUTDOWN: "Shut down computer after extraction finished",
    PowerAction.RESTART: "Restart computer after extraction finished",
    PowerAction.HIBERNATE: "Hibernate computer after extraction finished",
}
WARNING_TITLES = {
    PowerAction.SHUTDOWN: "Shutdown Warning",
    PowerAction.RESTART: "Restart Warning",
    PowerAction.HIBERNATE: "Hibernate Warning",
}
WARNING_VERBS = {
    PowerAction.SHUTDOWN: "shut down",
    PowerAction.RESTART: "restarted",
    PowerAction.HIBERNATE: "hibernated",
}
COUNTDOWN_SECONDS = 30


class PowerControl(Protocol):
    def perform(self, action: PowerAction) -> None:
        """Ask the system to act; raises OSError when it refuses."""
        ...


def can_hibernate(platform: str = sys.platform) -> bool:
    """macOS offers sleep, not hibernation, to applications."""
    return platform != "darwin"


def system_command(action: PowerAction, platform: str = sys.platform) -> list[str]:
    if platform.startswith("win"):
        return {
            PowerAction.SHUTDOWN: ["shutdown", "/s", "/t", "0"],
            PowerAction.RESTART: ["shutdown", "/r", "/t", "0"],
            PowerAction.HIBERNATE: ["shutdown", "/h"],
        }[action]
    if platform == "darwin":
        if action == PowerAction.HIBERNATE:
            raise OSError("This system cannot be hibernated by OpenAudioCopy")
        verb = "shut down" if action == PowerAction.SHUTDOWN else "restart"
        return ["osascript", "-e", f'tell application "System Events" to {verb}']
    return {
        PowerAction.SHUTDOWN: ["systemctl", "poweroff"],
        PowerAction.RESTART: ["systemctl", "reboot"],
        PowerAction.HIBERNATE: ["systemctl", "hibernate"],
    }[action]


class SystemPower:
    """The computer's own shutdown, restart and hibernate commands."""

    def perform(self, action: PowerAction) -> None:
        command = system_command(action)
        try:
            completed = subprocess.run(
                command, capture_output=True, text=True, timeout=30, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise OSError(
                f"The computer could not be {WARNING_VERBS[action]}: {error}"
            ) from error
        if completed.returncode:
            detail = (completed.stderr or completed.stdout).strip()
            raise OSError(
                f"The computer could not be {WARNING_VERBS[action]}: "
                + (detail or f"{command[0]} returned {completed.returncode}")
            )
