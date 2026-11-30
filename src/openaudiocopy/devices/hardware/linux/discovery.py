"""Identify whole SCSI optical devices from sysfs, including drives without media."""

import re
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode


@dataclass(frozen=True, slots=True)
class LinuxDevice:
    identifier: str
    name: str
    path: str
    major: int
    minor: int
    sysfs_path: Path
    firmware: str = ""
    connection: str = ""


def _connection(location: Path) -> str:
    """Name how a drive is attached, without the port it happens to be on.

    A drive behind a USB bridge is named by the bridge's vendor and product,
    because the bridge decides transfer limits and which commands pass. Any
    other drive is named by the bus its SCSI host hangs from.
    """
    for ancestor in location.parents:
        try:
            subsystem = (ancestor / "subsystem").resolve(strict=True).name
        except OSError:
            continue
        if subsystem in ("block", "scsi"):
            continue
        if subsystem != "usb":
            return subsystem

        try:
            vendor = (ancestor / "idVendor").read_text().strip()
            product = (ancestor / "idProduct").read_text().strip()
        except OSError:
            # A USB interface; the device that carries the IDs is above it.
            continue
        return f"usb:{vendor}:{product}".lower()
    return ""


def discover_devices(
    cancel: CancellationToken,
    root: Path = Path("/sys/class/block"),
    device_root: Path = Path("/dev"),
) -> tuple[LinuxDevice, ...]:
    cancel.check()
    try:
        entries = sorted(root.iterdir())
    except OSError as error:
        raise DeviceError(
            DeviceErrorCode.UNSUPPORTED, "Linux optical discovery requires sysfs"
        ) from error

    devices = []
    for entry in entries:
        cancel.check()
        if not re.fullmatch(r"[A-Za-z0-9_-]+", entry.name):
            continue

        try:
            if (entry / "device/type").read_text().strip() != "5" or (
                entry / "partition"
            ).exists():
                continue

            major, minor = map(int, (entry / "dev").read_text().strip().split(":"))
            name = " ".join(
                (entry / f"device/{field}").read_text().strip()
                for field in ("vendor", "model")
            )
            location = entry.resolve(strict=True)
        except FileNotFoundError:
            # A device can disappear between enumeration and property reads.
            continue
        except (OSError, ValueError) as error:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                f"Cannot identify optical device {entry.name}: {error}",
            ) from error

        if major < 0 or minor < 0:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid optical device number"
            )

        try:
            firmware = (entry / "device/rev").read_text().strip()
        except OSError:
            firmware = ""  # Sequential reads do not require firmware metadata.

        devices.append(
            LinuxDevice(
                f"linux:{location}",
                name.strip() or "Optical drive",
                str(device_root / entry.name),
                major,
                minor,
                location,
                firmware,
                _connection(location),
            )
        )

    return tuple(devices)
