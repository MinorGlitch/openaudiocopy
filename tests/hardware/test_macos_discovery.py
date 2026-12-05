"""IORegistry discovery includes the disc properties below the matched drive."""

import plistlib
import subprocess
from types import SimpleNamespace

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.application.setup import SetupDrive
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.macos import registry
from openaudiocopy.devices.hardware.macos.backend import MacOSBackend
from openaudiocopy.ui.settings.setup_pages import DrivePage


@pytest.mark.parametrize("media_class", ["IOCDMedia", "IODVDMedia", None])
def test_registry_discovery_and_setup_detect_inserted_cd(
    monkeypatch: pytest.MonkeyPatch,
    qtbot: QtBot,
    media_class: str | None,
) -> None:
    def start_query(arguments: list[str], **_kwargs: object) -> SimpleNamespace:
        media = []
        if media_class is not None:
            node = {"IOObjectClass": media_class, "IORegistryEntryID": 200}
            # ioreg -c selects the drive's properties. Descendant properties
            # are only included with -l, including the whole-disc BSD name.
            if "-l" in arguments:
                node.update({"Whole": True, "BSD Name": "disk7"})
            media.append(node)
        payload = plistlib.dumps(
            [
                {
                    "IOObjectClass": "IODVDServices",
                    "IORegistryEntryID": 90,
                    "Device Characteristics": {
                        "Vendor Name": "Vendor",
                        "Product Name": "DVD RW",
                        "Product Revision Level": "1.0",
                    },
                    "IORegistryEntryChildren": [
                        {
                            "IOObjectClass": "IODVDBlockStorageDriver",
                            "IORegistryEntryChildren": media,
                        }
                    ],
                }
            ]
        )
        return SimpleNamespace(
            communicate=lambda timeout=None: (payload, b""),
            poll=lambda: 0,
            returncode=0,
        )

    monkeypatch.setattr(
        registry,
        "subprocess",
        SimpleNamespace(
            Popen=start_query,
            PIPE=subprocess.PIPE,
            TimeoutExpired=subprocess.TimeoutExpired,
        ),
    )
    monkeypatch.setattr(
        "openaudiocopy.devices.hardware.macos.backend._boot_id", lambda: "test-boot"
    )
    token = CancellationToken()
    present = media_class == "IOCDMedia"
    (drive,) = registry.read_registry(token)
    assert drive.bsd_name == ("disk7" if present else None)
    assert drive.generation == ("200" if present else None)

    (listing,) = HardwareService(MacOSBackend()).discover(token)
    assert listing.media_present == present
    page = DrivePage()
    qtbot.addWidget(page)
    page.display(SetupDrive(listing=listing))
    assert page.detect.isEnabled() == present
    assert page.disc.text() == ("CD inserted" if present else "No CD")
    assert "Mac restarts" in page.name.toolTip()
