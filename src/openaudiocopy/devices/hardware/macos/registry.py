"""Read optical drive and media generations from the macOS IORegistry."""

import plistlib
import re
import subprocess
import time
from dataclasses import dataclass
from xml.parsers.expat import ExpatError

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode


@dataclass(frozen=True, slots=True)
class RegistryDrive:
    identifier: str
    name: str
    bsd_name: str | None
    generation: str | None
    firmware: str = ""
    connection: str = ""


def read_registry(cancel: CancellationToken) -> tuple[RegistryDrive, ...]:
    cancel.check()
    try:
        # -c selects drive roots, but their child media properties require -l.
        # Without them an inserted CD has neither Whole nor BSD Name here.
        process = subprocess.Popen(
            ["/usr/sbin/ioreg", "-a", "-l", "-r", "-c", "IOCDBlockStorageDevice"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as error:
        raise DeviceError(
            DeviceErrorCode.DISCONNECTED, f"Cannot query optical drives: {error}"
        ) from error

    deadline = time.monotonic() + 5
    try:
        while True:
            cancel.check()
            if time.monotonic() >= deadline:
                raise DeviceError(
                    DeviceErrorCode.TIMEOUT, "Optical drive discovery timed out"
                )

            try:
                output, _errors = process.communicate(timeout=0.05)
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()

    cancel.check()
    if process.returncode:
        raise DeviceError(
            DeviceErrorCode.READ_FAILED, "IORegistry could not enumerate optical drives"
        )

    return parse_registry(output)


def _children(node: dict[str, object]) -> list[dict[str, object]]:
    children = node.get("IORegistryEntryChildren", [])
    if not isinstance(children, list) or any(
        not isinstance(child, dict) for child in children
    ):
        raise ValueError("Invalid registry children")

    return children


def _media(node: dict[str, object]) -> list[dict[str, object]]:
    found = []
    pending = [node]
    visited = 0
    while pending:
        current = pending.pop()
        visited += 1
        if visited > 4096:
            raise ValueError("Optical device registry is too large")

        if current.get("IOObjectClass") == "IOCDMedia" and current.get("Whole") is True:
            found.append(current)
        else:
            pending.extend(_children(current))

    return found


def parse_registry(data: bytes) -> tuple[RegistryDrive, ...]:
    if not data.strip():
        return ()

    if len(data) > 4 * 1024 * 1024:
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Optical device registry is too large"
        )

    try:
        roots = plistlib.loads(data)
        if not isinstance(roots, list):
            raise ValueError("Expected optical device list")

        drives = []
        for root in roots:
            if (
                not isinstance(root, dict)
                or type(root.get("IORegistryEntryID")) is not int
            ):
                raise ValueError("Missing optical device identity")

            characteristics = root.get("Device Characteristics", {})
            if not isinstance(characteristics, dict):
                raise ValueError("Invalid device characteristics")

            names = [
                characteristics.get(key, "") for key in ("Vendor Name", "Product Name")
            ]
            if any(not isinstance(name, str) for name in names):
                raise ValueError("Invalid device name")

            name = (
                " ".join(str(name).strip() for name in names).strip() or "Optical drive"
            )
            revision = characteristics.get("Product Revision Level", "")
            firmware = revision.strip() if isinstance(revision, str) else ""
            protocol = root.get("Protocol Characteristics", {})
            interconnect = (
                protocol.get("Physical Interconnect", "")
                if isinstance(protocol, dict)
                else ""
            )
            connection = interconnect.strip() if isinstance(interconnect, str) else ""
            media = _media(root)
            if len(media) > 1:
                raise ValueError("Multiple whole CD media for one drive")

            bsd_name = None
            generation = None
            if media:
                bsd_name = media[0].get("BSD Name")
                media_id = media[0].get("IORegistryEntryID")
                if not isinstance(bsd_name, str) or not re.fullmatch(
                    r"disk\d+", bsd_name
                ):
                    raise ValueError("Invalid whole CD device name")

                if type(media_id) is not int:
                    raise ValueError("Missing media generation")

                generation = str(media_id)

            drives.append(
                RegistryDrive(
                    f"macos:{root['IORegistryEntryID']}",
                    name,
                    bsd_name,
                    generation,
                    firmware,
                    connection,
                )
            )

        if len({drive.identifier for drive in drives}) != len(drives):
            raise ValueError("Duplicate optical device identity")

        return tuple(drives)
    except (ValueError, TypeError, ExpatError) as error:
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, f"Invalid optical drive registry: {error}"
        ) from error
