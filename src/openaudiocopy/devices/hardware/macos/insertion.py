"""Keep one insertion identity across our own exclusive-access handoff."""

from dataclasses import dataclass

from .registry import RegistryDrive


@dataclass(frozen=True, slots=True)
class _Insertion:
    firmware: str
    physical: str
    logical: str


class Insertions:
    """Only native-verified handoffs may connect two IOCDMedia generations.

    The hardware service serializes these operations per drive. A same-TOC
    replacement, removal, firmware change or unverified close starts anew.
    """

    def __init__(self) -> None:
        self._current: dict[str, _Insertion] = {}

    def generation(self, drive: RegistryDrive) -> str | None:
        if drive.generation is None:
            self._current.pop(drive.identifier, None)
            return None

        previous = self._current.get(drive.identifier)
        if (
            previous is None
            or previous.physical != drive.generation
            or previous.firmware != drive.firmware
        ):
            previous = _Insertion(
                firmware=drive.firmware,
                physical=drive.generation,
                logical=drive.generation,
            )
            self._current[drive.identifier] = previous
        return previous.logical

    def released(self, drive: RegistryDrive, replacement: int | None) -> None:
        previous = self._current.get(drive.identifier)
        if (
            replacement is None
            or previous is None
            or previous.physical != drive.generation
            or previous.firmware != drive.firmware
        ):
            self._current.pop(drive.identifier, None)
            return

        self._current[drive.identifier] = _Insertion(
            firmware=previous.firmware,
            physical=str(replacement),
            logical=previous.logical,
        )

    def disconnected(self, present: set[str]) -> None:
        for identifier in self._current.keys() - present:
            del self._current[identifier]
